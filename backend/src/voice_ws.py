"""Cloudflare-tunnel friendly voice loop: WebSocket + raw PCM, no WebRTC.

Browser captures 16 kHz mono PCM and streams it over wss://<host>/voice, which
survives carrier-grade NAT because it is plain HTTPS traffic through the tunnel.
Pipeline: energy VAD -> Whisper -> DeepSeek (stream) -> MiniMax or edge-tts.
"""
import asyncio
import json
import os
import re
import time

import av
import numpy as np
from aiohttp import ClientSession, ClientTimeout, web
from faster_whisper import WhisperModel
from openai import AsyncOpenAI

SR_IN = 16000          # browser -> server
SR_OUT = 24000         # server -> browser
FRAME_MS = 64
MIN_SPEECH_S = 0.2
SILENCE_HANG_S = 0.38
MAX_SEGMENT_S = 25.0
VPAD_THRESHOLD = 0.008

MINIMAX_BASES = {'cn': 'https://api.minimaxi.com', 'global': 'https://api.minimax.io'}
SYSTEM_PROMPT = '你是一个中文语音助手。用口语回答，最多两句，每句不超过二十个字，不要列表、不要 Markdown、不要解释你在做什么。'

_whisper = None
_whisper_lock = asyncio.Lock()


async def get_whisper():
    global _whisper
    async with _whisper_lock:
        if _whisper is None:
            path = os.getenv('WHISPER_MODEL', 'base')
            _whisper = await asyncio.to_thread(
                WhisperModel, path, device='cpu', compute_type='int8', cpu_threads=2, local_files_only=True)
    return _whisper


def rms_level(block: np.ndarray) -> float:
    if block.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(block.astype(np.float32)))) / 32768.0)


def decode_to_pcm(raw: bytes) -> bytes:
    """Decode mp3/wav bytes to 24 kHz mono s16le PCM."""
    out = bytearray()
    with av.open(__import__('io').BytesIO(raw)) as container:
        resampler = av.AudioResampler(format='s16', layout='mono', rate=SR_OUT)
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                out += resampled.to_ndarray().tobytes()
        for resampled in resampler.resample(None):
            out += resampled.to_ndarray().tobytes()
    return bytes(out)


async def tts_minimax(text, key, region, model, voice):
    base = MINIMAX_BASES.get(region, MINIMAX_BASES['cn'])
    payload = {
        'model': model, 'text': text, 'stream': False, 'language_boost': 'Chinese',
        'voice_setting': {'voice_id': voice, 'speed': 1, 'vol': 1, 'pitch': 0},
        'audio_setting': {'sample_rate': SR_OUT, 'bitrate': 128000, 'format': 'mp3', 'channel': 1},
    }
    async with ClientSession(timeout=ClientTimeout(total=25)) as session:
        async with session.post(base + '/v1/t2a_v2', json=payload,
                                headers={'Authorization': f'Bearer {key}'}) as resp:
            if resp.status != 200:
                raise RuntimeError(f'minimax_http_{resp.status}')
            data = await resp.json()
    code = (data.get('base_resp') or {}).get('status_code', 0)
    if code != 0:
        raise RuntimeError(f'minimax_status_{code}')
    audio = (data.get('data') or {}).get('audio')
    if not audio:
        raise RuntimeError('minimax_empty_audio')
    return decode_to_pcm(bytes.fromhex(audio))


async def tts_sapi(text):
    """Offline Windows SAPI fallback: always produces audio, no network needed."""
    import subprocess, tempfile, os
    path = os.path.join(tempfile.gettempdir(), f'sapi-{os.getpid()}-{abs(hash(text)) % 100000}.wav')
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "try { $s.SelectVoice('Microsoft Huihui Desktop') } catch {}; "
        f"$s.SetOutputToWaveFile('{path}'); $s.Speak({json.dumps(text, ensure_ascii=False)}); $s.Dispose()"
    )
    try:
        await asyncio.to_thread(lambda: subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
            timeout=25, capture_output=True))
        raw = await asyncio.to_thread(lambda: open(path, 'rb').read())
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if not raw:
        raise RuntimeError('sapi_empty')
    return decode_to_pcm(raw)

async def tts_edge(text):
    import edge_tts
    communicate = edge_tts.Communicate(text, 'zh-CN-XiaoxiaoNeural')
    raw = bytearray()
    async for chunk in communicate.stream():
        if chunk['type'] == 'audio':
            raw += chunk['data']
    if not raw:
        raise RuntimeError('edge_tts_empty')
    return decode_to_pcm(bytes(raw))


class Session:
    def __init__(self, ws, config):
        self.ws = ws
        self.config = config
        self.access = ''
        self.deepseek_key = ''
        self.minimax_key = ''
        self.region = 'cn'
        self.model = 'speech-2.8-turbo'
        self.voice = 'Chinese (Mandarin)_Lyrical_Voice'
        self.persona = ''
        self.deepseek_model = ''
        self.tts_engine = 'fast'
        self.history = []
        self.buffer = np.empty(0, dtype=np.int16)
        self.speaking = False
        self.silence = 0.0
        self.segment = np.empty(0, dtype=np.int16)
        self.worker: asyncio.Task | None = None
        self.aborted = False

    async def send_event(self, **payload):
        await self.ws.send_str(json.dumps(payload, ensure_ascii=False))

    def reset_buffer(self):
        self.buffer = np.empty(0, dtype=np.int16)
        self.segment = np.empty(0, dtype=np.int16)
        self.speaking = False
        self.silence = 0.0

    def feed(self, pcm: bytes) -> bytes | None:
        """Append audio; return a finished speech segment (s16le) when one ends."""
        block = np.frombuffer(pcm, dtype=np.int16)
        if block.size == 0:
            return None
        level = rms_level(block)
        frame_s = block.size / SR_IN
        if level >= VPAD_THRESHOLD:
            self.speaking = True
            self.silence = 0.0
            self.segment = np.concatenate([self.segment, block]) if self.segment.size else block.copy()
        elif self.speaking:
            self.silence += frame_s
            self.segment = np.concatenate([self.segment, block]) if self.segment.size else block.copy()
            if self.silence >= SILENCE_HANG_S:
                return self._close_segment()
        if self.segment.size and self.segment.size / SR_IN >= MAX_SEGMENT_S:
            return self._close_segment()
        return None

    def _close_segment(self):
        audio = self.segment
        duration = audio.size / SR_IN
        self.reset_buffer()
        if duration < MIN_SPEECH_S:
            return None
        return audio.tobytes()

    async def transcribe(self, pcm: bytes) -> str:
        model = await get_whisper()
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

        def run():
            parts, _ = model.transcribe(samples, language='zh', beam_size=1, condition_on_previous_text=False, without_timestamps=True, vad_filter=False)
            return ''.join(p.text.strip() for p in parts)

        return (await asyncio.to_thread(run)).strip()

    async def reply(self, text: str):
        client = AsyncOpenAI(api_key=self.deepseek_key, base_url='https://api.deepseek.com', timeout=25)
        messages = [{'role': 'system', 'content': (self.persona + '\n' if self.persona else '') + SYSTEM_PROMPT}]
        messages += self.history[-8:]
        messages.append({'role': 'user', 'content': text})
        model = self.deepseek_model or os.getenv('DEEPSEEK_MODEL', 'deepseek-flash')
        print(f'/voice llm request model={model} chars={len(text)}', flush=True)
        stream = await asyncio.wait_for(client.chat.completions.create(
            model=model, messages=messages, stream=True), 20)
        print('/voice llm stream open', flush=True)

        # Sentences are synthesised concurrently; one sender keeps playback order.
        queue: asyncio.Queue = asyncio.Queue()
        sender = asyncio.create_task(self._send_worker(queue))
        buffer, spoken, first = '', '', True
        try:
            async for chunk in stream:
                delta = (chunk.choices[0].delta.content or '') if chunk.choices else ''
                if not delta:
                    continue
                if first:
                    first = False
                    await self.send_event(type='state', state='speaking')
                buffer += delta
                spoken += delta
                await self.send_event(type='assistant_delta', text=delta)
                while True:
                    match = re.search(r'[。！？!?；;\n]', buffer)
                    if not match:
                        break
                    sentence, buffer = buffer[:match.end()], buffer[match.end():]
                    await queue.put(asyncio.create_task(self._synthesize(sentence)))
            if buffer.strip():
                await queue.put(asyncio.create_task(self._synthesize(buffer)))
            await queue.put(None)
            await sender
        finally:
            if not sender.done():
                sender.cancel()
        self.history.append({'role': 'user', 'content': text})
        self.history.append({'role': 'assistant', 'content': spoken})
        print(f'/voice llm done chars={len(spoken)}', flush=True)

    async def _send_worker(self, queue: asyncio.Queue):
        while True:
            task = await queue.get()
            if task is None:
                return
            try:
                pcm = await task
            except Exception as exc:  # noqa: BLE001
                print(f'/voice tts failed: {type(exc).__name__} {exc}', flush=True)
                await self.send_event(type='error', code='tts_failed', detail=str(exc)[:160])
                continue
            await self._emit(pcm)

    async def _emit(self, pcm: bytes):
        if not pcm:
            return
        # 400 ms frames: fewer round trips through the tunnel, smoother playback
        step = int(SR_OUT * 0.4) * 2
        for offset in range(0, len(pcm), step):
            if self.aborted:
                return
            await self.ws.send_bytes(pcm[offset:offset + step])

    async def _synthesize(self, sentence: str) -> bytes:
        sentence = sentence.strip()
        if not sentence:
            return b''
        if self.minimax_key and self.tts_engine == 'minimax':
            try:
                return await asyncio.wait_for(
                    tts_minimax(sentence, self.minimax_key, self.region, self.model, self.voice), 15)
            except Exception as exc:  # noqa: BLE001
                print(f'/voice minimax tts failed: {type(exc).__name__} {exc}', flush=True)
                await self.send_event(type='notice', text='MiniMax 合成失败，改用内置音色。')
        try:
            return await asyncio.wait_for(tts_edge(sentence), 12)
        except Exception as exc:  # noqa: BLE001
            print(f'/voice edge tts failed: {type(exc).__name__} {exc}', flush=True)
            return await asyncio.wait_for(tts_sapi(sentence), 25)

    async def handle_segment(self, pcm: bytes):
        self.aborted = False
        await self.send_event(type='state', state='thinking')
        try:
            text = await asyncio.wait_for(self.transcribe(pcm), 40)
        except Exception as exc:  # noqa: BLE001
            print(f'/voice stt failed: {type(exc).__name__} {exc}', flush=True)
            await self.send_event(type='error', code='stt_failed', detail=str(exc)[:160])
            await self.send_event(type='state', state='listening')
            return
        print(f'/voice stt: {text}', flush=True)
        if not text:
            await self.send_event(type='state', state='listening')
            return
        await self.send_event(type='final', text=text)
        try:
            await self.reply(text)
        except Exception as exc:  # noqa: BLE001
            print(f'/voice reply failed: {type(exc).__name__} {exc}', flush=True)
            await self.send_event(type='error', code='llm_failed', detail=str(exc)[:200])
        finally:
            if not self.aborted:
                await self.send_event(type='state', state='listening')


async def voice_handler(request):
    config = request.app['voice_config']
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    session = Session(ws, config)
    try:
        async for message in ws:
            if message.type == web.WSMsgType.TEXT:
                try:
                    payload = json.loads(message.data)
                except ValueError:
                    continue
                kind = payload.get('type')
                if kind == 'start':
                    if not config.public or payload.get('access') == config.access_key:
                        session.deepseek_key = str(payload.get('deepseekKey', ''))[:200]
                        session.minimax_key = str(payload.get('minimaxKey', ''))[:400]
                        session.region = payload.get('region', 'cn')
                        session.model = payload.get('model', 'speech-2.8-turbo')
                        session.voice = payload.get('voice', 'Chinese (Mandarin)_Lyrical_Voice')
                        session.persona = str(payload.get('persona', ''))[:4000]
                        session.deepseek_model = str(payload.get('deepseekModel', ''))[:80]
                        session.tts_engine = 'minimax' if payload.get('ttsEngine') == 'minimax' else 'fast'
                        session.reset_buffer()
                        await session.send_event(type='ready')
                        await session.send_event(type='state', state='listening')
                    else:
                        await session.send_event(type='error', code='access_key_rejected')
                elif kind == 'interrupt':
                    session.aborted = True
                    if session.worker and not session.worker.done():
                        session.worker.cancel()
                    session.reset_buffer()
                    await session.send_event(type='state', state='listening')
                elif kind == 'ping':
                    await session.send_event(type='pong')
            elif message.type == web.WSMsgType.BINARY:
                segment = session.feed(message.data)
                if segment:
                    if session.worker and not session.worker.done():
                        session.aborted = True
                        session.worker.cancel()
                    session.worker = asyncio.create_task(session.handle_segment(segment))
    finally:
        if session.worker and not session.worker.done():
            session.worker.cancel()
        await ws.close()
    return ws
