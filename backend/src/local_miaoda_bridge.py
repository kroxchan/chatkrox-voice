"""LiveKit voice bridge: legacy Mac loopback and authenticated public mode."""
import asyncio
import json
import os
import platform
import re
import secrets
import time
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import av
import numpy as np
from aiohttp import ClientError, ClientSession, ClientTimeout, web
from faster_whisper import WhisperModel
from livekit import api, rtc
from livekit.agents import APIStatusError, Agent, AgentSession, room_io, stt, tts, utils
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.plugins import silero

from agent import build_llm
from persona import normalize_persona, build_instructions, GREETING_INSTRUCTIONS
from local_voice_test import OfflineSTT
from minimax_tts import MiniMaxTTS, BASES, MODELS, DEFAULT_VOICE, query_voices

from bridge_config import BridgeConfig
from bridge_security import make_security


_deepseek_cache = {}


async def validate_deepseek(api_key):
    # Cache the verdict for two minutes so repeated dial attempts do not pay the
    # extra round trip (and so a slow DeepSeek edge cannot stall the whole join).
    now = time.monotonic()
    cached = _deepseek_cache.get(api_key)
    if cached and cached[1] > now:
        return cached[0]
    verdict = await _validate_deepseek_uncached(api_key)
    _deepseek_cache[api_key] = (verdict, now + 120)
    if len(_deepseek_cache) > 32:
        for key in list(_deepseek_cache)[:-16]:
            _deepseek_cache.pop(key, None)
    return verdict


async def _validate_deepseek_uncached(api_key):
    try:
        async with ClientSession(timeout=ClientTimeout(total=8)) as client:
            async with client.get('https://api.deepseek.com/models',
                                  headers={'Authorization': f'Bearer {api_key}'}) as response:
                if response.status == 401: return 'deepseek_key_rejected'
                if response.status == 402: return 'deepseek_balance'
                if response.status == 429: return 'deepseek_rate_limit'
                if response.status != 200: return 'deepseek_unavailable'
                data = await response.json()
                ids = {entry.get('id') for entry in data.get('data', [])}
                if os.getenv('DEEPSEEK_MODEL', 'deepseek-flash') not in ids:
                    return 'deepseek_model_unavailable'
    except (TimeoutError, ClientError, OSError, ValueError):
        return 'deepseek_unavailable'
    return None


class ChineseSTT(OfflineSTT):
    async def _recognize_impl(self, buffer, *, language, conn_options):
        audio = rtc.combine_audio_frames(buffer)
        if audio.sample_rate != 16000:
            resampler = rtc.AudioResampler(audio.sample_rate, 16000, num_channels=audio.num_channels)
            audio = rtc.combine_audio_frames(resampler.push(audio) + resampler.flush())
        samples = np.frombuffer(audio.data, dtype=np.int16).astype(np.float32) / 32768
        if audio.num_channels > 1:
            samples = samples.reshape(-1, audio.num_channels).mean(axis=1)

        def decode():
            parts, _ = self._whisper.transcribe(samples, language='zh', beam_size=2, condition_on_previous_text=False)
            return ''.join(s.text.strip() for s in parts)

        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                               alternatives=[stt.SpeechData(language='zh', text=await asyncio.to_thread(decode))])


class MacTTS(tts.TTS):
    def __init__(self):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1)

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        return MacSpeech(tts=self, input_text=text, conn_options=conn_options)


class MacSpeech(tts.ChunkedStream):
    async def _run(self, output_emitter):
        with TemporaryDirectory(prefix='miaoda-voice-') as folder:
            source, audio = Path(folder) / 'reply.txt', Path(folder) / 'speech.aiff'
            source.write_text(self.input_text, encoding='utf-8')
            proc = await asyncio.create_subprocess_exec('/usr/bin/say', '-v', 'Tingting', '-f', str(source), '-o', str(audio), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                if await proc.wait() != 0:
                    raise RuntimeError('macOS TTS failed')
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=24000,
                                      num_channels=1, mime_type='audio/pcm', frame_size_ms=20)
            resampler = av.AudioResampler(format='s16', layout='mono', rate=24000)
            with av.open(str(audio)) as container:
                for frame in container.decode(audio=0):
                    for resampled in resampler.resample(frame):
                        output_emitter.push(resampled.to_ndarray().tobytes())
                for resampled in resampler.resample(None):
                    output_emitter.push(resampled.to_ndarray().tobytes())


async def run():
    config = BridgeConfig.from_env()
    model = WhisperModel(os.getenv('WHISPER_MODEL', 'base'), device='cpu', compute_type='int8', cpu_threads=2, local_files_only=True)
    vad = silero.VAD.load(min_silence_duration=.75)
    key, secret = os.environ['LOCAL_LIVEKIT_KEY'], os.environ['LOCAL_LIVEKIT_SECRET']
    jobs = set()
    diagnostics = set()
    issuing = asyncio.Lock()

    def token(name, identity, agent=False):
        g = api.VideoGrants(room_join=True, room=name, can_publish_sources=['microphone'],
                            can_update_own_metadata=agent, can_publish=True, can_subscribe=True, can_publish_data=agent)
        t = api.AccessToken(key, secret).with_identity(identity).with_grants(g).with_ttl(timedelta(minutes=12))
        if agent:
            t.with_kind('agent').with_name('DeepSeek').with_attributes({'lk.agent.state': 'initializing'})
        return t.to_jwt()

    async def serve_call(name, user, deepseek_key, tts_settings=None, persona='', ready=None):
        room = rtc.Room()
        call_vad = silero.VAD.load(min_silence_duration=.75) if config.max_calls > 1 else vad
        recognizer = stt.StreamAdapter(stt=ChineseSTT(model), vad=call_vad)
        voice_engine = MiniMaxTTS(**tts_settings) if tts_settings else MacTTS()
        synth = tts.StreamAdapter(tts=voice_engine)
        agent = Agent(instructions=build_instructions(persona), llm=build_llm(deepseek_key))
        conn = asyncio.Event()
        departure = asyncio.Event()
        session = AgentSession(stt=recognizer, tts=synth, vad=call_vad, aec_warmup_duration=0,
                               turn_handling={'turn_detection': 'vad', 'interruption': {'mode': 'vad', 'min_duration': .18, 'enabled': True}})

        async def report(stage, text):
            async def send():
                if room.isconnected():
                    await room.local_participant.publish_data(
                        json.dumps({'stage': stage, 'text': text}, ensure_ascii=False),
                        reliable=True, topic='voice.status', destination_identities=[user])
            task = asyncio.create_task(send())
            diagnostics.add(task)
            def sent(done):
                diagnostics.discard(done)
                if not done.cancelled(): done.exception()
            task.add_done_callback(sent)

        def schedule_report(stage, text):
            asyncio.create_task(report(stage, text))

        @session.on('user_state_changed')
        def user_state(ev):
            if ev.new_state == 'speaking': schedule_report('speech', '后端已检测到你的语音')

        @session.on('user_input_transcribed')
        def transcript(ev):
            if ev.is_final and ev.transcript.strip():
                schedule_report('transcript', f'识别到：{ev.transcript[:500]}')

        @session.on('conversation_item_added')
        def answer(ev):
            if getattr(ev.item, 'role', None) == 'assistant' and ev.item.text_content:
                schedule_report('reply', f'助手：{ev.item.text_content[:500]}')

        @session.on('error')
        def error(ev):
            kind = getattr(ev.error, 'type', '')
            if kind == 'tts_error' and tts_settings:
                cause = getattr(ev.error, 'error', None)
                code = str(cause)
                messages = {'minimax_key_rejected':'MiniMax Key 鉴权失败。',
                            'minimax_balance':'MiniMax 余额不足。',
                            'minimax_rate_limit':'MiniMax 触发限流。',
                            'minimax_parameters_invalid':'MiniMax 模型或音色参数不被接受。'}
                message = next((text for key,text in messages.items() if key in code),
                               'MiniMax 语音合成失败，请检查账户、音色或网络。')
                schedule_report('tts_error', message + ' 没有自动切回 Mac 音色。')
            else:
                stage = 'model_error' if kind == 'llm_error' else 'pipeline_error'
                schedule_report(stage, '模型调用失败，请检查 Key、余额或网络。' if stage == 'model_error' else '语音处理发生错误，请查看本机服务终端。')
            print('pipeline error type:', type(ev.error).__name__, flush=True)

        @room.on('participant_connected')
        def on_join(p):
            if p.identity == user:
                conn.set()

        @room.on('participant_disconnected')
        def on_leave(p):
            if p.identity == user:
                departure.set()

        try:
            await room.connect(config.rtc_internal, token(name, 'deepseek', True))
            if ready is not None and not ready.done(): ready.set_result(True)
            if user in room.remote_participants:
                conn.set()
            await asyncio.wait_for(conn.wait(), 30)
            await session.start(agent=agent, room=room, record=False,
                                room_options=room_io.RoomOptions(participant_identity=user))
            print('session connected; model greeting requested', flush=True)
            await report('tts', f'当前声音：MiniMax / {tts_settings["model"]} / {tts_settings["voice"]}' if tts_settings else '当前声音：Mac 本机 Tingting')
            await report('ready', '语音服务已接通，正在请求 DeepSeek 开场回复')
            session.generate_reply(instructions=GREETING_INSTRUCTIONS, allow_interruptions=True)
            await asyncio.wait_for(departure.wait(), config.call_seconds)
        except TimeoutError:
            pass
        finally:
            if ready is not None and not ready.done(): ready.set_result(False)
            await session.aclose()
            await recognizer.aclose()
            await synth.aclose()
            await room.disconnect()

    def done(task):
        jobs.discard(task)
        if not task.cancelled() and task.exception():
            print('session error:', type(task.exception()).__name__, flush=True)

    def cors():
        return {'Access-Control-Allow-Origin': config.origin, 'Access-Control-Allow-Methods': 'POST, OPTIONS',
                'Access-Control-Allow-Headers': 'Content-Type, Authorization', 'Access-Control-Allow-Private-Network': 'true',
                'Cache-Control': 'no-store', 'Vary': 'Origin'}

    async def issue(request):
        started = time.monotonic()
        if request.method == 'OPTIONS':
            return web.Response(status=204, headers=cors())
        if issuing.locked() or len(jobs) >= config.max_calls:
            print(f'/token rejected busy (jobs={len(jobs)})', flush=True)
            return web.json_response({'error': 'local_backend_busy'}, status=429, headers=cors())
        async with issuing:
            try:
                settings = await request.json()
            except (ValueError, web.HTTPBadRequest):
                return web.json_response({'error': 'invalid_request'}, status=400, headers=cors())
            deepseek_key = settings.get('apiKey', '') if isinstance(settings, dict) else ''
            if not isinstance(deepseek_key, str) or not re.fullmatch(r'sk-[A-Za-z0-9_-]{12,120}', deepseek_key):
                return web.json_response({'error': 'invalid_key_format'}, status=400, headers=cors())
            try:
                persona = normalize_persona(settings.get('persona', ''))
            except ValueError:
                return web.json_response({'error':'persona_invalid'},status=400,headers=cors())
            provider = settings.get('ttsProvider', 'mac')
            if provider == 'mac' and (config.public or platform.system() != 'Darwin'):
                return web.json_response({'error':'tts_provider_unavailable'},status=400,headers=cors())
            tts_settings = None
            if provider == 'minimax':
                minimax_key = settings.get('minimaxKey', '')
                region, voice_model = settings.get('minimaxRegion', 'cn'), settings.get('minimaxModel', 'speech-2.8-turbo')
                voice = settings.get('minimaxVoice', DEFAULT_VOICE)
                if not isinstance(minimax_key,str) or not 16 <= len(minimax_key) <= 8192 or any(c.isspace() for c in minimax_key):
                    return web.json_response({'error':'minimax_key_missing'},status=400,headers=cors())
                if not isinstance(region,str) or not isinstance(voice_model,str) or region not in BASES or voice_model not in MODELS or not isinstance(voice,str) or not 1 <= len(voice) <= 200:
                    return web.json_response({'error':'minimax_parameters_invalid'},status=400,headers=cors())
                tts_settings = {'api_key':minimax_key,'region':region,'model':voice_model,'voice':voice}
            elif provider != 'mac':
                return web.json_response({'error':'minimax_parameters_invalid'},status=400,headers=cors())
            failure = await validate_deepseek(deepseek_key)
            if failure:
                return web.json_response({'error': failure}, status=502, headers=cors())
            ident = secrets.token_hex(10)
            room_name, user = f'deepseek-{ident}', f'browser-{ident}'
            ready = asyncio.get_running_loop().create_future()
            job = asyncio.create_task(serve_call(room_name, user, deepseek_key, tts_settings, persona, ready))
            jobs.add(job)
            job.add_done_callback(done)
            try:
                connected = await asyncio.wait_for(ready, 20)
            except TimeoutError:
                connected = False
            if not connected:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
                print(f'/token agent_unavailable after {time.monotonic()-started:.1f}s', flush=True)
                return web.json_response({'error':'agent_unavailable'},status=503,headers=cors())
            print(f'/token ok room={room_name} agent_ready={time.monotonic()-started:.1f}s', flush=True)
            return web.json_response({'server_url': config.rtc_public, 'participant_token': token(room_name, user)}, headers=cors())

    voice_query_lock = asyncio.Lock()

    async def voices(request):
        if request.method == 'OPTIONS': return web.Response(status=204,headers=cors())
        if voice_query_lock.locked():
            return web.json_response({'error':'minimax_query_busy'},status=429,headers=cors())
        try: settings=await request.json()
        except (ValueError,web.HTTPBadRequest):
            return web.json_response({'error':'invalid_request'},status=400,headers=cors())
        if not isinstance(settings,dict):
            return web.json_response({'error':'invalid_request'},status=400,headers=cors())
        mini_key,region=settings.get('minimaxKey',''),settings.get('minimaxRegion','cn')
        if not isinstance(mini_key,str) or not 16 <= len(mini_key) <= 8192 or any(c.isspace() for c in mini_key):
            return web.json_response({'error':'minimax_key_missing'},status=400,headers=cors())
        if not isinstance(region,str) or region not in BASES:
            return web.json_response({'error':'minimax_parameters_invalid'},status=400,headers=cors())
        async with voice_query_lock:
            try: result=await query_voices(mini_key,region)
            except APIStatusError as error:
                known=['minimax_key_rejected','minimax_balance','minimax_rate_limit','minimax_parameters_invalid','minimax_unavailable','minimax_invalid_response']
                code=next((c for c in known if c in str(error)),'minimax_unavailable')
                return web.json_response({'error':code},status=502,headers=cors())
            return web.json_response({'voices':result},headers=cors())

    async def health(request):
        return web.json_response({'ok':True,'mode':'public' if config.public else 'local',
                                  'ttsProviders':['minimax'] if config.public or platform.system()!='Darwin' else ['mac','minimax'],
                                  'activeCalls':len(jobs),'maxCalls':config.max_calls})

    app = web.Application(client_max_size=49152, middlewares=[make_security(config)])
    app['voice_config'] = config
    from voice_ws import voice_handler
    app.router.add_route('GET', '/voice', voice_handler)
    from voice_ws import activate_handler
    app.router.add_route('POST', '/activate', activate_handler)
    from voice_ws import memory_handler
    app.router.add_route('GET', '/memory', memory_handler)
    from voice_ws import account_handler
    app.router.add_route('GET', '/account', account_handler)
    from voice_ws import stats_handler
    app.router.add_route('GET', '/stats', stats_handler)
    app.router.add_route('OPTIONS', '/stats', stats_handler)
    app.router.add_route('OPTIONS', '/account', account_handler)
    app.router.add_route('POST', '/memory', memory_handler)
    app.router.add_route('OPTIONS', '/memory', memory_handler)
    app.router.add_route('OPTIONS', '/activate', activate_handler)
    import asyncio as _asyncio
    from voice_ws import warmup as _voice_warmup
    _asyncio.create_task(_voice_warmup())
    app.router.add_route('GET', '/health', health)
    app.router.add_route('OPTIONS', '/health', health)
    app.router.add_route('POST', '/minimax/voices', voices)
    app.router.add_route('OPTIONS', '/minimax/voices', voices)
    app.router.add_route('POST', '/token', issue)
    app.router.add_route('OPTIONS', '/token', issue)
    from device_api import (bootstrap_handler, activate_compat_handler,
                            bind_page_handler, bind_handler, device_voice_handler)
    app.router.add_route('POST', '/chatkrox/v1/device/bootstrap/', bootstrap_handler)
    app.router.add_route('POST', '/chatkrox/v1/device/bootstrap/activate', activate_compat_handler)
    app.router.add_route('GET', '/chatkrox/bind', bind_page_handler)
    app.router.add_route('POST', '/chatkrox/bind', bind_handler)
    app.router.add_route('GET', '/chatkrox/v1/voice/', device_voice_handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, config.listen, config.port).start()
    print('Voice bridge ready; mode:', 'public' if config.public else 'local', flush=True)
    try:
        if config.runtime_seconds > 0:
            await asyncio.sleep(config.runtime_seconds)
        else:
            await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        for job in jobs.copy():
            job.cancel()
        await asyncio.gather(*list(jobs), return_exceptions=True)
        for task in diagnostics.copy(): task.cancel()
        await asyncio.gather(*list(diagnostics), return_exceptions=True)


if __name__ == '__main__':
    asyncio.run(run())
