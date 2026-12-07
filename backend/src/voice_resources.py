"""Shared capacity and bounded CPU work; no LiveKit imports."""
import asyncio
from concurrent.futures import ThreadPoolExecutor


class CallPool:
    def __init__(self, limit):
        self.limit = limit
        self.active = set()

    def acquire(self):
        if len(self.active) >= self.limit:
            return None
        lease = object()
        self.active.add(lease)
        return lease

    def release(self, lease):
        self.active.discard(lease)

    @property
    def count(self):
        return len(self.active)


class WhisperRuntime:
    """One model per app; one native inference at a time, no unbounded queue.

    Cancelling Python cannot kill an in-flight native inference. Its future stays
    reserved until the thread returns; later requests get stt_busy rather than
    accumulating orphan threads. Idle apps import/load neither Whisper nor LK.
    """
    def __init__(self):
        self.model = None
        self.pending = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='voice-whisper')
        self.closed = False

    async def run(self, fn):
        if self.closed or self.pending is not None:
            raise RuntimeError('stt_busy')
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self.executor, fn)
        self.pending = future
        def finished(done):
            if self.pending is done:
                self.pending = None
            if not done.cancelled():
                done.exception()
        future.add_done_callback(finished)
        return await asyncio.shield(future)

    async def get_model(self):
        if self.model is None:
            def load():
                import os
                from faster_whisper import WhisperModel
                self.model = WhisperModel(os.getenv('WHISPER_MODEL', 'base'), device='cpu',
                                          compute_type='int8', cpu_threads=2, local_files_only=True)
                return self.model
            await self.run(load)
        return self.model

    async def transcribe(self, pcm):
        model = await self.get_model()
        def decode():
            import numpy as np
            samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
            parts, _ = model.transcribe(samples, language='zh', beam_size=1,
                                       condition_on_previous_text=False, without_timestamps=True, vad_filter=False)
            return ''.join(p.text.strip() for p in parts).strip()[:4000]
        return await self.run(decode)

    async def close(self):
        self.closed = True
        try:
            if self.pending is not None:
                await asyncio.shield(self.pending)
        finally:
            self.executor.shutdown(wait=False, cancel_futures=True)
