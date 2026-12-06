"""Loopback voice integration test; synthetic English audio, no microphone or cloud STT/TTS."""
import asyncio
import secrets
import tempfile
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel
from livekit import api, rtc
from livekit.agents import Agent, AgentSession, stt, tts, utils
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.plugins import silero

from agent import build_llm

URL = 'ws://127.0.0.1:7880'
RATE = 16000


async def flite(text):
    with tempfile.TemporaryDirectory(prefix='livekit-voice-') as directory:
        path = Path(directory) / 'speech.txt'
        path.write_text(text.encode('ascii', errors='replace').decode(), encoding='ascii')
        proc = await asyncio.create_subprocess_exec(
            'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
            '-i', f'flite=textfile={path}:voice=slt', '-ac', '1', '-ar', str(RATE),
            '-f', 's16le', 'pipe:1', stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            raw, _ = await proc.communicate()
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode or not raw:
            raise RuntimeError('Offline speech synthesis failed')
        return raw


class OfflineSTT(stt.STT):
    def __init__(self, model):
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._whisper = model

    async def _recognize_impl(self, buffer, *, language, conn_options):
        audio = rtc.combine_audio_frames(buffer)
        if audio.sample_rate != RATE:
            resampler = rtc.AudioResampler(audio.sample_rate, RATE, num_channels=audio.num_channels)
            audio = rtc.combine_audio_frames(resampler.push(audio) + resampler.flush())
        samples = np.frombuffer(audio.data, dtype=np.int16).astype(np.float32) / 32768
        if audio.num_channels > 1:
            samples = samples.reshape(-1, audio.num_channels).mean(axis=1)

        def decode():
            segments, _ = self._whisper.transcribe(samples, language='en', beam_size=2, condition_on_previous_text=False)
            return ' '.join(s.text.strip() for s in segments).strip()

        text = await asyncio.to_thread(decode)
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                               alternatives=[stt.SpeechData(language='en', text=text)])


class OfflineTTS(tts.TTS):
    def __init__(self):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=RATE, num_channels=1)

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        return FliteStream(tts=self, input_text=text, conn_options=conn_options)


class FliteStream(tts.ChunkedStream):
    async def _run(self, output_emitter):
        result = await flite(self.input_text)
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=RATE, num_channels=1,
                                  mime_type='audio/pcm', frame_size_ms=20)
        output_emitter.push(result)


def token(room, who):
    return (api.AccessToken('devkey', 'secret').with_identity(who)
            .with_grants(api.VideoGrants(room_join=True, room=room)).to_jwt())


async def inject(source, raw):
    frame_bytes = RATE // 50 * 2
    raw += b'\0' * (RATE * 2)
    for i in range(0, len(raw), frame_bytes):
        data = raw[i:i + frame_bytes].ljust(frame_bytes, b'\0')
        await source.capture_frame(rtc.AudioFrame(data, RATE, 1, frame_bytes // 2))
        await asyncio.sleep(.019)


async def main():
    model = WhisperModel('tiny.en', device='cpu', compute_type='int8', cpu_threads=2, local_files_only=True)
    vad = silero.VAD.load(min_silence_duration=.42, activation_threshold=.48)
    synth = tts.StreamAdapter(tts=OfflineTTS())
    recognizer = stt.StreamAdapter(stt=OfflineSTT(model), vad=vad)
    agent = Agent(instructions='You are a voice assistant. Reply in English, in one short plain sentence. If asked a math question, say the answer as a word.', llm=build_llm())
    session = AgentSession(stt=recognizer, tts=synth, vad=vad, aec_warmup_duration=0,
                           turn_handling={'turn_detection': 'vad', 'interruption': {'mode': 'vad', 'min_duration': .18, 'enabled': True}})
    peer, agent_room = rtc.Room(), rtc.Room()
    source = rtc.AudioSource(RATE, 1, queue_size_ms=100)
    first_audio, second_audio = await asyncio.gather(
        flite('What is two plus two?'), flite('Excuse me, please stop. What is three plus four?'))
    audio_started = asyncio.Event()
    stats = {'non_silent_frames': 0}
    consumers = []
    user_texts, answers = asyncio.Queue(), asyncio.Queue()

    async def consume(track):
        stream = rtc.AudioStream.from_track(track=track, sample_rate=RATE, num_channels=1)
        try:
            async for ev in stream:
                samples = np.frombuffer(ev.frame.data, dtype=np.int16).astype(np.float32)
                if samples.size and np.mean(samples * samples) > 100**2:
                    stats['non_silent_frames'] += 1
                    audio_started.set()
        finally:
            await stream.aclose()

    @peer.on('track_subscribed')
    def on_track(track, _pub, _participant):
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            consumers.append(asyncio.create_task(consume(track)))

    @session.on('user_input_transcribed')
    def on_transcript(event):
        if event.is_final and event.transcript.strip():
            print('STT:', event.transcript, flush=True)
            user_texts.put_nowait(event.transcript)

    @session.on('conversation_item_added')
    def on_item(event):
        item = event.item
        if getattr(item, 'role', None) == 'assistant' and item.text_content:
            print(f'ASSISTANT (interrupted={item.interrupted}): {item.text_content}', flush=True)
            answers.put_nowait((item.text_content, item.interrupted))

    name = 'local-deepseek-' + secrets.token_hex(4)
    try:
        await asyncio.gather(peer.connect(URL, token(name, 'test-peer')), agent_room.connect(URL, token(name, 'local-agent')))
        track = rtc.LocalAudioTrack.create_audio_track('synthetic English input', source)
        await peer.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        await session.start(agent=agent, room=agent_room, record=False)
        await asyncio.sleep(.65)
        await inject(source, first_audio)
        first_transcript = await asyncio.wait_for(user_texts.get(), 12)
        answer, interrupted = await asyncio.wait_for(answers.get(), 22)
        if interrupted or 'four' not in answer.lower() and '4' not in answer:
            raise RuntimeError('First reply did not match the test')
        await asyncio.wait_for(audio_started.wait(), 8)
        print('PASS: question audio → STT → DeepSeek → TTS → audio received by peer', flush=True)
        audio_started.clear()
        previous_frames = stats['non_silent_frames']
        scripted = session.say('Here is a long message to test the interruption. ' * 9, allow_interruptions=True)
        await asyncio.wait_for(audio_started.wait(), 12)
        await inject(source, second_audio)
        clipped, interrupted = await asyncio.wait_for(answers.get(), 12)
        if not interrupted or not clipped.startswith('Here is'):
            raise RuntimeError('Speech was not interrupted by the incoming voice')
        print('PASS: incoming speech interrupted the scripted playback', flush=True)
        await asyncio.wait_for(user_texts.get(), 18)
        audio_started.clear()
        answer, interrupted = await asyncio.wait_for(answers.get(), 22)
        if interrupted or not scripted.interrupted:
            raise RuntimeError('Unexpected follow-up interruption')
        await asyncio.wait_for(audio_started.wait(), 8)
        if 'seven' not in answer.lower() and '7' not in answer:
            raise RuntimeError('Follow-up reply did not match the test')
        assert stats['non_silent_frames'] > previous_frames
        print('PASS: DeepSeek answered the follow-up after interruption', flush=True)
    finally:
        await session.aclose()
        for task in consumers:
            task.cancel()
        await asyncio.gather(*consumers, return_exceptions=True)
        await asyncio.gather(peer.disconnect(), agent_room.disconnect(), return_exceptions=True)
        await source.aclose()
        await recognizer.aclose()
        await synth.aclose()


if __name__ == '__main__':
    asyncio.run(asyncio.wait_for(main(), 80))
