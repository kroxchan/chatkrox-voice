"""Mac loopback integration test. Synthetic Chinese input, deterministic LLM stub.
No microphone, no user Key, no external LLM call. A separate LiveKit port is used.
Run from backend root: .venv/bin/python src/mac_pipeline_smoke.py
"""
import asyncio
import os
import secrets
from pathlib import Path

import aiohttp
from faster_whisper import WhisperModel
from livekit import api, rtc
from livekit.agents import Agent, AgentSession, stt, tts
from livekit.plugins import silero
from agent import build_llm
from local_miaoda_bridge import ChineseSTT, MacTTS

ROOT = Path(__file__).resolve().parent.parent
URL = 'ws://127.0.0.1:7890'
RATE = 16000

class TestAgent(Agent):
    async def llm_node(self, chat_ctx, tools, model_settings):
        last = next((m.text_content for m in reversed(chat_ctx.items)
                     if getattr(m, 'role', '') == 'user'), '')
        yield '七。' if '三' in last or '3' in last else '二。'

async def synthesize(text):
    synth = MacTTS()
    resampler = rtc.AudioResampler(24000, RATE, num_channels=1)
    frames = []
    async with synth.synthesize(text) as stream:
        async for event in stream:
            frames.extend(resampler.push(event.frame))
    frames.extend(resampler.flush())
    await synth.aclose()
    return rtc.combine_audio_frames(frames).data.tobytes()

async def inject(source, raw):
    raw = bytes(RATE // 5 * 2) + raw + bytes(RATE * 2)
    for offset in range(0, len(raw), 640):
        data = raw[offset:offset + 640].ljust(640, b'\0')
        await source.capture_frame(rtc.AudioFrame(data, RATE, 1, 320))
        await asyncio.sleep(.019)

async def main():
    room_name = 'isolated-smoke-' + secrets.token_hex(6)
    key, secret = 'smoke-local', secrets.token_hex(32)
    env = {**os.environ, 'LIVEKIT_KEYS': f'{key}: {secret}'}
    server = await asyncio.create_subprocess_exec(
        str(Path(os.getenv('LIVEKIT_SERVER_BIN', 'livekit-server'))), '--bind', '127.0.0.1',
        '--node-ip', '127.0.0.1', '--udp-port', '7892', '--config-body',
        'port: 7890\nrtc:\n  tcp_port: 0\n  use_external_ip: false\n  enable_loopback_candidate: true\n  interfaces:\n    includes: [lo0]\nlogging:\n  level: error',
        env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    peer, agent_room = rtc.Room(), rtc.Room()
    session = None
    consumers = []
    source = rtc.AudioSource(RATE, 1, queue_size_ms=100)
    recognizer, synth = None, None
    def token(who, agent=False):
        t = api.AccessToken(key, secret).with_identity(who).with_grants(api.VideoGrants(
            room_join=True, room=room_name, can_publish_sources=['microphone'],
            can_update_own_metadata=agent))
        if agent: t.with_kind('agent').with_attributes({'lk.agent.state':'initializing'})
        return t.to_jwt()
    try:
        async with aiohttp.ClientSession() as client:
            for _ in range(30):
                try:
                    async with client.get('http://127.0.0.1:7890/') as r:
                        if r.status == 200: break
                except aiohttp.ClientError: pass
                await asyncio.sleep(.2)
        model = WhisperModel(str(ROOT/'whisper-base'), device='cpu', compute_type='int8', cpu_threads=2, local_files_only=True)
        vad = silero.VAD.load(min_silence_duration=.75)
        recognizer = stt.StreamAdapter(stt=ChineseSTT(model), vad=vad)
        synth = tts.StreamAdapter(tts=MacTTS())
        session = AgentSession(stt=recognizer, tts=synth, vad=vad, aec_warmup_duration=0,
            turn_handling={'turn_detection':'vad','interruption':{'mode':'vad','min_duration':.18,'enabled':True}})
        texts, answers = asyncio.Queue(), asyncio.Queue()
        sound = asyncio.Event()
        @session.on('user_input_transcribed')
        def text(ev):
            if ev.is_final and ev.transcript.strip():
                print('Synthetic STT:',ev.transcript,flush=True); texts.put_nowait(ev.transcript)
        @session.on('conversation_item_added')
        def reply(ev):
            if getattr(ev.item,'role','')=='assistant' and ev.item.text_content:
                print('Stub/TTS:',ev.item.text_content,'interrupted=',ev.item.interrupted,flush=True)
                answers.put_nowait((ev.item.text_content,ev.item.interrupted))
        async def consume(track):
            stream=rtc.AudioStream.from_track(track=track)
            try:
                async for ev in stream:
                    if any(abs(n)>150 for n in ev.frame.data): sound.set()
            finally: await stream.aclose()
        @peer.on('track_subscribed')
        def subscribed(track,pub,participant):
            if track.kind==rtc.TrackKind.KIND_AUDIO: consumers.append(asyncio.create_task(consume(track)))
        await asyncio.gather(peer.connect(URL,token('synthetic-client')),agent_room.connect(URL,token('synthetic-agent',True)))
        await peer.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track('Synthetic Chinese',source),
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        await session.start(agent=TestAgent(instructions='test',llm=build_llm('sk-placeholder-no-network-call')),room=agent_room,record=False)
        first, second = await asyncio.gather(synthesize('你好，请问一加一等于几？'),synthesize('三加四等于几？'))
        await inject(source,first)
        transcript = await asyncio.wait_for(texts.get(),25)
        answer, clipped = await asyncio.wait_for(answers.get(),25)
        await asyncio.wait_for(sound.wait(),8)
        assert transcript and '二' in answer and not clipped
        print('PASS: synthetic Chinese uplink → STT → LLM stub → Mac TTS → audible downlink',flush=True)
        await asyncio.sleep(1.5)
        sound.clear()
        long_speech = session.say('这是一段用于测试插话打断的中文语音，我们现在继续播放。'*8,allow_interruptions=True)
        await asyncio.wait_for(sound.wait(),20)
        await asyncio.sleep(1)
        await inject(source,second)
        await asyncio.wait_for(texts.get(),25)
        clipped_text, clipped = await asyncio.wait_for(answers.get(),25)
        assert clipped and len(clipped_text) < 30, 'Old playback was not recorded as truncated'
        followup, clipped = await asyncio.wait_for(answers.get(),25)
        assert '七' in followup and not clipped
        print('PASS: synthetic Chinese interruption stopped old playback and generated follow-up audio',flush=True)
        print('LIMITATION: real DeepSeek API and human Chrome microphone not tested.',flush=True)
    finally:
        if session: await session.aclose()
        for c in consumers: c.cancel()
        await asyncio.gather(*consumers,return_exceptions=True)
        await asyncio.gather(peer.disconnect(),agent_room.disconnect(),return_exceptions=True)
        await source.aclose()
        if recognizer: await recognizer.aclose()
        if synth: await synth.aclose()
        if server.returncode is None:
            server.terminate(); await server.wait()

if __name__=='__main__':
    asyncio.run(asyncio.wait_for(main(),150))
