"""Authenticated PCM WebSocket route. No LiveKit imports or model warm-up.
16 kHz mono s16le up; 24 kHz mono s16le down. Energy VAD is not semantic
turn detection. A ready event accepts configuration, not provider credentials.
"""
import asyncio
import io
import json
import os
import platform
import re
import secrets
import time
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory

import av
import numpy as np
from aiohttp import ClientSession, ClientTimeout, web
from openai import AsyncOpenAI
from minimax_common import BASES, MODELS, DEFAULT_VOICE, error_code, ProviderError
from persona import normalize_persona, build_instructions

SR_IN, SR_OUT = 16000, 24000
MIN_SPEECH_S, SILENCE_HANG_S = .2, .38
MAX_SEGMENT_S, VPAD_THRESHOLD = 25., .008
MAX_PCM_FRAME = 16000  # <= 500 ms, even number of bytes
MAX_CONTROL = 32768
MAX_PCM_OUTPUT = SR_OUT * 2 * 30  # <= 30 seconds per sentence
AUTH_CLOSE = 1008


def start_settings(payload, config):
    if not isinstance(payload, dict) or payload.get('type') != 'start':
        raise ValueError('start_required')
    access = payload.get('access', '')
    if config.public and (not isinstance(access, str) or not secrets.compare_digest(access.encode(), config.access_key.encode())):
        raise ValueError('access_key_rejected')
    deepseek = payload.get('deepseekKey', '')
    if not isinstance(deepseek, str) or not re.fullmatch(r'sk-[A-Za-z0-9_-]{12,120}', deepseek):
        raise ValueError('invalid_key_format')
    mini = payload.get('minimaxKey', '')
    if not isinstance(mini, str) or (mini and (not 16 <= len(mini) <= 8192 or any(c.isspace() or ord(c) < 32 for c in mini))):
        raise ValueError('minimax_key_invalid')
    engine = payload.get('ttsEngine', 'fast')
    if engine not in ('fast', 'minimax') or (engine == 'minimax' and not mini):
        raise ValueError('minimax_key_missing')
    region, model, voice = payload.get('region', 'cn'), payload.get('model', 'speech-2.8-turbo'), payload.get('voice', DEFAULT_VOICE)
    if (not isinstance(region, str) or region not in BASES or not isinstance(model, str) or model not in MODELS
            or not isinstance(voice, str) or not 1 <= len(voice) <= 200 or any(ord(c) < 32 for c in voice)):
        raise ValueError('minimax_parameters_invalid')
    persona = normalize_persona(payload.get('persona', ''))
    llm_model = payload.get('deepseekModel', '') or os.getenv('DEEPSEEK_MODEL', 'deepseek-flash')
    if not isinstance(llm_model, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', llm_model):
        raise ValueError('deepseek_model_invalid')
    fallback = payload.get('allowTtsFallback', False)
    if not isinstance(fallback, bool):
        raise ValueError('tts_fallback_invalid')
    return dict(deepseek_key=deepseek, minimax_key=mini, region=region, model=model,
                voice=voice, persona=persona, deepseek_model=llm_model,
                tts_engine=engine, allow_fallback=fallback)


def rms_level(block):
    if not block.size:
        return 0.
    return float(np.sqrt(np.mean(np.square(block.astype(np.float32)))) / 32768.)


def decode_to_pcm(raw):
    out = bytearray()
    with av.open(io.BytesIO(raw)) as container:
        resampler = av.AudioResampler(format='s16', layout='mono', rate=SR_OUT)
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                out.extend(resampled.to_ndarray().astype('<i2', copy=False).tobytes())
                if len(out) > MAX_PCM_OUTPUT:
                    raise RuntimeError('tts_audio_limit')
        for resampled in resampler.resample(None):
            out.extend(resampled.to_ndarray().astype('<i2', copy=False).tobytes())
    if len(out) > MAX_PCM_OUTPUT:
        raise RuntimeError('tts_audio_limit')
    return bytes(out)


async def tts_minimax(text, key, region, model, voice):
    payload = {'model': model, 'text': text, 'stream': False, 'language_boost': 'Chinese',
               'voice_setting': {'voice_id': voice, 'speed': 1, 'vol': 1, 'pitch': 0},
               'audio_setting': {'sample_rate': SR_OUT, 'bitrate': 128000, 'format': 'mp3', 'channel': 1}}
    async with ClientSession(timeout=ClientTimeout(total=25)) as client:
        async with client.post(BASES[region] + '/v1/t2a_v2', json=payload,
                               headers={'Authorization': f'Bearer {key}'}) as response:
            if response.status != 200:
                raise ProviderError({401: 'minimax_key_rejected', 403: 'minimax_key_rejected',
                                     402: 'minimax_balance', 429: 'minimax_rate_limit'}.get(response.status, 'minimax_unavailable'))
            raw = await response.content.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise RuntimeError('tts_audio_limit')
            data = json.loads(raw)
    code = (data.get('base_resp') or {}).get('status_code', 0)
    if code != 0:
        raise ProviderError(error_code(code))
    audio = (data.get('data') or {}).get('audio')
    if not isinstance(audio, str) or not audio:
        raise ProviderError('minimax_empty_audio')
    return decode_to_pcm(bytes.fromhex(audio))


# Text and output path are JSON input, never interpolated into executable source.
SAPI_SCRIPT = """$ErrorActionPreference='Stop';
[Console]::InputEncoding=[System.Text.Encoding]::UTF8;
$p=ConvertFrom-Json ([Console]::In.ReadToEnd());
Add-Type -AssemblyName System.Speech;
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;
try { try { $s.SelectVoice('Microsoft Huihui Desktop') } catch {};
$s.SetOutputToWaveFile([string]$p.path); $s.Speak([string]$p.text) }
finally { $s.Dispose() }
"""


async def tts_sapi(text):
    if platform.system() != 'Windows':
        raise RuntimeError('sapi_unavailable')
    import base64
    command = base64.b64encode(SAPI_SCRIPT.encode('utf-16le')).decode('ascii')
    with TemporaryDirectory(prefix='voice-sapi-') as directory:
        path = Path(directory) / 'speech.wav'
        process = await asyncio.create_subprocess_exec('powershell', '-NoProfile', '-NonInteractive',
                  '-EncodedCommand', command, stdin=asyncio.subprocess.PIPE,
                  stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(process.communicate(json.dumps({'text': text, 'path': str(path)}, ensure_ascii=False).encode('utf-8')), 25)
            if process.returncode != 0 or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                raise RuntimeError('sapi_failed')
            return decode_to_pcm(path.read_bytes())
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


async def tts_edge(text):
    import edge_tts  # optional extra; never imported during WS-only startup
    raw = bytearray()
    async for chunk in edge_tts.Communicate(text, 'zh-CN-XiaoxiaoNeural').stream():
        if chunk['type'] == 'audio':
            raw.extend(chunk['data'])
            if len(raw) > 1024 * 1024:
                raise RuntimeError('tts_audio_limit')
    if not raw:
        raise RuntimeError('edge_tts_empty')
    return decode_to_pcm(bytes(raw))


class Session:
    def __init__(self, ws, runtime, settings):
        self.ws, self.runtime = ws, runtime
        self.__dict__.update(settings)
        self.history = []
        self.worker = None
        self.aborted = False
        self.reset_buffer()

    async def send_event(self, **payload):
        if not self.ws.closed:
            await asyncio.wait_for(self.ws.send_str(json.dumps(payload, ensure_ascii=False)), 5)

    def reset_buffer(self):
        self.segment = bytearray()
        self.speaking = False
        self.silence = 0.
        self.voiced_samples = 0

    def feed(self, pcm):
        block = np.frombuffer(pcm, dtype='<i2')
        if rms_level(block) >= VPAD_THRESHOLD:
            self.speaking = True
            self.silence = 0.
            self.voiced_samples += block.size
        elif self.speaking:
            self.silence += block.size / SR_IN
        if self.speaking:
            remaining = int(MAX_SEGMENT_S * SR_IN * 2) - len(self.segment)
            self.segment.extend(pcm[:remaining])
        if self.speaking and (self.silence >= SILENCE_HANG_S or len(self.segment) >= MAX_SEGMENT_S * SR_IN * 2):
            result = bytes(self.segment) if self.voiced_samples / SR_IN >= MIN_SPEECH_S else None
            self.reset_buffer()
            return result
        return None

    async def interrupt(self):
        self.aborted = True
        if self.worker is not None:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
        self.reset_buffer()

    async def close(self):
        await self.interrupt()
        self.history.clear()
        self.deepseek_key = self.minimax_key = self.persona = ''

    async def handle_segment(self, pcm):
        self.aborted = False
        await self.send_event(type='state', state='thinking')
        try:
            text = await asyncio.wait_for(self.runtime.transcribe(pcm), 40)
        except Exception as error:
            # Only fixed error codes and exception types; no text, keys or payloads.
            print('/voice stt failed:', type(error).__name__, flush=True)
            await self.send_event(type='error', code='stt_busy' if str(error) == 'stt_busy' else 'stt_failed')
            await self.send_event(type='state', state='listening')
            return
        if text:
            await self.send_event(type='final', text=text)
            try:
                await asyncio.wait_for(self.reply(text), 90)
            except Exception as error:
                print('/voice reply failed:', type(error).__name__, flush=True)
                await self.send_event(type='error', code='llm_failed')
        if not self.aborted:
            await self.send_event(type='state', state='listening')

    async def reply(self, text):
        queue = asyncio.Queue(maxsize=2)
        pending = set()
        sender = None
        stream = None
        client = AsyncOpenAI(api_key=self.deepseek_key, base_url='https://api.deepseek.com', timeout=25, max_retries=0)
        spoken, buffer = '', ''
        async def enqueue(sentence):
            # Wait for room BEFORE creating work; at most four sentence tasks.
            while queue.full():
                if sender.done():
                    await sender
                    raise RuntimeError('tts_sender_closed')
                await asyncio.sleep(.01)
            task = asyncio.create_task(self._synthesize(sentence))
            pending.add(task)
            await queue.put(task)
        try:
            messages = [{'role': 'system', 'content': build_instructions(self.persona)}] + self.history[-8:] + [{'role': 'user', 'content': text}]
            stream = await asyncio.wait_for(client.chat.completions.create(model=self.deepseek_model,
                                           messages=messages, stream=True, max_tokens=512), 20)
            sender = asyncio.create_task(self._send_worker(queue, pending))
            async for chunk in stream:
                delta = (chunk.choices[0].delta.content or '') if chunk.choices else ''
                delta = delta[:max(0, 2000 - len(spoken))]
                if not delta:
                    continue
                if not spoken:
                    await self.send_event(type='state', state='speaking')
                spoken += delta
                buffer += delta
                await self.send_event(type='assistant_delta', text=delta)
                while buffer:
                    match = re.search(r'[。！？!?；;\n]', buffer)
                    end = match.end() if match and match.end() <= 200 else 200 if len(buffer) >= 200 else 0
                    if not end:
                        break
                    sentence, buffer = buffer[:end], buffer[end:]
                    await enqueue(sentence)
                if len(spoken) >= 2000:
                    break
            if buffer.strip():
                await enqueue(buffer)
            await queue.put(None)
            await sender
            self.history = (self.history + [{'role': 'user', 'content': text}, {'role': 'assistant', 'content': spoken}])[-8:]
        finally:
            tasks = list(pending) + ([sender] if sender is not None else [])
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                if stream is not None:
                    await stream.close()
            finally:
                await client.close()

    async def _send_worker(self, queue, pending):
        while True:
            task = await queue.get()
            if task is None:
                return
            try:
                pcm = await task
                await self._emit(pcm)
            except Exception as error:
                print('/voice tts failed:', type(error).__name__, flush=True)
                await self.send_event(type='error', code=error.code if isinstance(error, ProviderError) else 'tts_failed')
            finally:
                pending.discard(task)

    async def _emit(self, pcm):
        if len(pcm) > MAX_PCM_OUTPUT:
            raise RuntimeError('tts_audio_limit')
        step = int(SR_OUT * .4) * 2
        for offset in range(0, len(pcm), step):
            if self.aborted or self.ws.closed:
                return
            await asyncio.wait_for(self.ws.send_bytes(pcm[offset:offset + step]), 5)

    async def _synthesize(self, sentence):
        if not sentence.strip():
            return b''
        if self.tts_engine == 'minimax':
            try:
                return await asyncio.wait_for(tts_minimax(sentence, self.minimax_key, self.region, self.model, self.voice), 25)
            except Exception:
                if not self.allow_fallback:
                    raise
                await self.send_event(type='notice', text='已启用声音兜底：MiniMax 失败，切换内置音色。')
        try:
            return await asyncio.wait_for(tts_edge(sentence), 12)
        except Exception:
            return await tts_sapi(sentence)


async def voice_handler(request):
    config, pool = request.app['voice_config'], request.app['call_pool']
    lease = pool.acquire()  # includes connections waiting for authentication
    if lease is None:
        return web.json_response({'error': 'local_backend_busy'}, status=429)
    ws = web.WebSocketResponse(heartbeat=25, timeout=2, max_msg_size=MAX_CONTROL)
    ws.headers.update(request.get('cors_headers', {}))
    session = None
    async def reject(code):
        if not ws.closed:
            await ws.send_json({'type': 'error', 'code': code})
            await ws.close(code=AUTH_CLOSE, message=code.encode())
    try:
        await ws.prepare(request)
        request.app['voice_sockets'].add(ws)
        try:
            message = await ws.receive(timeout=config.ws_auth_seconds)
            if message.type != web.WSMsgType.TEXT or len(message.data.encode()) > MAX_CONTROL:
                raise ValueError('start_required')
            settings = start_settings(json.loads(message.data), config)
        except TimeoutError:
            await reject('start_timeout')
            return ws
        except (ValueError, TypeError, AttributeError) as error:
            # Never reflect arbitrary JSON or exceptions to the caller.
            safe = {'access_key_rejected', 'invalid_key_format', 'minimax_key_missing',
                    'persona_invalid', 'start_required', 'minimax_key_invalid',
                    'minimax_parameters_invalid', 'deepseek_model_invalid', 'tts_fallback_invalid'}
            await reject(str(error) if str(error) in safe else 'invalid_start')
            return ws
        session = Session(ws, request.app['whisper_runtime'], settings)
        await session.send_event(type='ready')
        await session.send_event(type='state', state='listening')
        deadline = time.monotonic() + config.call_seconds
        tokens, updated = float(SR_IN * 2 * 2), time.monotonic()
        messages, turns = deque(), deque()
        while not ws.closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await reject('call_time_limit')
                break
            try:
                message = await ws.receive(timeout=remaining)
            except TimeoutError:
                await reject('call_time_limit')
                break
            if message.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED, web.WSMsgType.ERROR):
                break
            now = time.monotonic()
            while messages and now - messages[0] >= 1:
                messages.popleft()
            if len(messages) >= 120:
                await reject('message_rate_limit')
                break
            messages.append(now)
            if message.type == web.WSMsgType.TEXT:
                try:
                    payload = json.loads(message.data)
                    if not isinstance(payload, dict):
                        raise ValueError()
                except ValueError:
                    await reject('invalid_control')
                    break
                if payload.get('type') == 'interrupt':
                    await session.interrupt()
                    await session.send_event(type='state', state='listening')
                elif payload.get('type') == 'ping':
                    await session.send_event(type='pong')
                else:  # includes repeated start; configuration is immutable per call
                    await reject('invalid_control')
                    break
            elif message.type == web.WSMsgType.BINARY:
                pcm = message.data
                tokens = min(SR_IN * 2 * 2, tokens + (now - updated) * SR_IN * 2 * 1.5)
                updated = now
                if not pcm or len(pcm) % 2 or len(pcm) > MAX_PCM_FRAME:
                    await reject('invalid_audio_frame')
                    break
                if len(pcm) > tokens:
                    await reject('audio_rate_limit')
                    break
                tokens -= len(pcm)
                segment = session.feed(pcm)
                if segment:
                    while turns and now - turns[0] >= 60:
                        turns.popleft()
                    if len(turns) >= 30:
                        await reject('turn_rate_limit')
                        break
                    turns.append(now)
                    await session.interrupt()
                    session.worker = asyncio.create_task(session.handle_segment(segment))
    finally:
        try:
            if session is not None:
                await session.close()
            if ws.prepared and not ws.closed:
                await ws.close()
        finally:
            request.app['voice_sockets'].discard(ws)
            pool.release(lease)
    return ws
