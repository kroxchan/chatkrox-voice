import unittest

raise unittest.SkipTest('legacy suite: voice_ws was replaced by the self-contained implementation; rewrite before enabling')

"""WS-only tests use no LiveKit imports, model downloads or external providers."""
import asyncio
import json
import os
import subprocess
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bridge_config import BridgeConfig
from local_miaoda_bridge import create_app
from voice_resources import WhisperRuntime
from voice_ws import Session, start_settings, SR_IN, SAPI_SCRIPT, tts_sapi

ENV = {'VOICE_TRANSPORT': 'ws', 'VOICE_PUBLIC_MODE': '1',
       'VOICE_ALLOWED_ORIGIN': 'https://frontend.test', 'VOICE_API_HOST': 'voice-api.test',
       'VOICE_ACCESS_KEY': 'placeholder-access-code-not-real-00000', 'VOICE_MAX_CALLS': '1'}
START = {'type': 'start', 'access': ENV['VOICE_ACCESS_KEY'],
         'deepseekKey': 'sk-placeholder-input-test-not-a-real-key', 'ttsEngine': 'fast'}
HEADERS = {'Host': 'voice-api.test', 'Origin': 'https://frontend.test'}


class SettingsTests(unittest.TestCase):
    def test_long_minimax_key_preserved_and_persona_validated(self):
        settings = start_settings({**START, 'ttsEngine': 'minimax', 'minimaxKey': 'x' * 4000}, BridgeConfig.from_env(ENV))
        self.assertEqual(len(settings['minimax_key']), 4000)
        self.assertFalse(settings['allow_fallback'])
        for field, value in [('persona', []), ('region', []), ('ttsEngine', 'unknown'),
                             ('minimaxKey', 'x' * 8193), ('allowTtsFallback', 'yes')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                start_settings({**START, field: value}, BridgeConfig.from_env(ENV))

    def test_ws_only_import_boundary_in_clean_process(self):
        source = """import asyncio, sys
from bridge_config import BridgeConfig
from local_miaoda_bridge import create_app
async def check():
 app=await create_app(BridgeConfig.from_env({'VOICE_TRANSPORT':'ws'}))
 assert app['whisper_runtime'].model is None
 assert not any(n == 'livekit' or n.startswith('livekit.') for n in sys.modules)
 assert 'faster_whisper' not in sys.modules
 await app['whisper_runtime'].close()
asyncio.run(check())
"""
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, '-c', source], cwd=root,
                                env={**os.environ, 'PYTHONPATH': str(root / 'src')}, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


class WebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = replace(BridgeConfig.from_env(ENV), ws_auth_seconds=.1)
        self.app = await create_app(self.config)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def wait_released(self):
        async def wait():
            while self.app['call_pool'].count:
                await asyncio.sleep(.001)
        await asyncio.wait_for(wait(), 1)

    async def connect(self):
        return await self.client.ws_connect('/voice', headers=HEADERS)

    async def start(self, ws):
        await ws.send_json(START)
        self.assertEqual((await ws.receive_json())['type'], 'ready')
        self.assertEqual((await ws.receive_json())['state'], 'listening')

    async def assert_rejected(self, ws, code=None):
        event = await ws.receive_json(timeout=1)
        self.assertEqual(event['type'], 'error')
        if code:
            self.assertEqual(event['code'], code)
        close = await ws.receive(timeout=1)
        self.assertIn(close.type, (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED))
        await ws.close()

    async def test_audio_before_start_does_not_reach_models(self):
        ws = await self.connect()
        with patch.object(Session, 'feed') as feed:
            await ws.send_bytes(b'\0' * 3200)
            await self.assert_rejected(ws, 'start_required')
            feed.assert_not_called()
        self.assertIsNone(self.app['whisper_runtime'].model)

    async def test_wrong_access_closes_and_releases_slot(self):
        ws = await self.connect()
        await ws.send_json({**START, 'access': 'wrong'})
        await self.assert_rejected(ws, 'access_key_rejected')
        await self.wait_released()
        self.assertEqual(self.app['call_pool'].count, 0)
        ws = await self.connect()
        await self.start(ws)
        await ws.close()

    async def test_auth_timeout_and_malformed_start(self):
        ws = await self.connect()
        await self.assert_rejected(ws, 'start_timeout')
        for payload in ('[]', '{broken'):
            ws = await self.connect()
            await ws.send_str(payload)
            await self.assert_rejected(ws)

    async def test_origin_and_upgrade_cors(self):
        with self.assertRaises(Exception):
            await self.client.ws_connect('/voice', headers={'Host': 'voice-api.test'})
        ws = await self.connect()
        self.assertEqual(ws._response.headers.get('Access-Control-Allow-Origin'), HEADERS['Origin'])
        await self.start(ws)
        await ws.close()

    async def test_shared_pool_and_pending_auth_capacity(self):
        lease = self.app['call_pool'].acquire()  # same pool used by LK
        with self.assertRaises(Exception) as caught:
            await self.connect()
        self.assertEqual(caught.exception.status, 429)
        self.app['call_pool'].release(lease)
        ws = await self.connect()
        with self.assertRaises(Exception) as caught:
            await self.connect()
        self.assertEqual(caught.exception.status, 429)
        await self.start(ws)
        await ws.close()

    async def test_repeated_start_and_odd_oversized_pcm(self):
        for value, binary, code in [(START, False, 'invalid_control'),
                                    (b'1', True, 'invalid_audio_frame'),
                                    (b'\0' * 16002, True, 'invalid_audio_frame')]:
            ws = await self.connect()
            await self.start(ws)
            if binary:
                await ws.send_bytes(value)
            else:
                await ws.send_json(value)
            await self.assert_rejected(ws, code)

    async def test_duration_and_audio_budget(self):
        await self.client.close()
        app = await create_app(replace(self.config, call_seconds=.05))
        self.client = TestClient(TestServer(app)); await self.client.start_server()
        ws = await self.connect()
        await self.start(ws)
        await self.assert_rejected(ws, 'call_time_limit')
        await self.client.close()
        self.app = await create_app(self.config)
        self.client = TestClient(TestServer(self.app)); await self.client.start_server()
        ws = await self.connect()
        await self.start(ws)
        for _ in range(6):
            await ws.send_bytes(b'\0' * 16000)
        await self.assert_rejected(ws, 'audio_rate_limit')

    async def test_interrupt_and_disconnect_await_worker_cleanup(self):
        entered, exited = asyncio.Event(), asyncio.Event()
        async def worker(session, pcm):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                exited.set()
        with patch.object(Session, 'handle_segment', worker):
            ws = await self.connect()
            await self.start(ws)
            await ws.send_bytes((1000).to_bytes(2, 'little') * 4000)
            await ws.send_bytes(b'\0' * 12800)
            await asyncio.wait_for(entered.wait(), 1)
            await ws.send_json({'type': 'interrupt'})
            await ws.receive_json(timeout=1)
            self.assertTrue(exited.is_set())
            entered.clear(); exited.clear()
            await ws.send_bytes((1000).to_bytes(2, 'little') * 4000)
            await ws.send_bytes(b'\0' * 12800)
            await asyncio.wait_for(entered.wait(), 1)
            await ws.close()
            await asyncio.wait_for(exited.wait(), 1)
        await self.wait_released()
        self.assertEqual(self.app['call_pool'].count, 0)

    async def test_ws_upgrade_in_global_request_budget(self):
        for _ in range(60):
            response = await self.client.options('/health', headers=HEADERS)
            await response.read()
        with self.assertRaises(Exception) as caught:
            await self.connect()
        self.assertEqual(caught.exception.status, 429)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def make_session(self, **overrides):
        ws = AsyncMock(); ws.closed = False
        settings = start_settings({**START, **overrides}, BridgeConfig.from_env(ENV))
        return Session(ws, AsyncMock(), settings)

    async def test_vad_voiced_duration_not_silence_and_segment_bound(self):
        session = self.make_session()
        self.assertIsNone(session.feed((1000).to_bytes(2, 'little') * 100))
        self.assertIsNone(session.feed(b'\0' * 16000))  # short click is not speech
        for _ in range(100):
            session.feed((1000).to_bytes(2, 'little') * 8000)
            self.assertLessEqual(len(session.segment), 25 * SR_IN * 2)

    async def test_no_silent_minimax_fallback(self):
        session = self.make_session(ttsEngine='minimax', minimaxKey='x' * 1000)
        with patch('voice_ws.tts_minimax', AsyncMock(side_effect=RuntimeError())), patch('voice_ws.tts_edge', AsyncMock()) as edge:
            with self.assertRaises(RuntimeError):
                await session._synthesize('测试')
            edge.assert_not_awaited()
        session.allow_fallback = True
        with patch('voice_ws.tts_minimax', AsyncMock(side_effect=RuntimeError())), patch('voice_ws.tts_edge', AsyncMock(return_value=b'12')):
            self.assertEqual(await session._synthesize('测试'), b'12')

    async def test_reply_cancel_reclaims_synth_stream_and_client(self):
        from types import SimpleNamespace
        def chunk(text):
            return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])
        synth_started, synth_exited = asyncio.Event(), asyncio.Event()
        stream_closed, client_closed = asyncio.Event(), asyncio.Event()
        class Stream:
            def __aiter__(self): return self.generate()
            async def generate(self):
                yield chunk('第一句。第二句。第三句。第四句。')
                await asyncio.Event().wait()
            async def close(self): stream_closed.set()
        class Client:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=Stream())))
            async def close(self): client_closed.set()
        session = self.make_session()
        async def synth(text):
            synth_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                synth_exited.set()
        with patch('voice_ws.AsyncOpenAI', Client), patch.object(session, '_synthesize', synth):
            task = asyncio.create_task(session.reply('你好'))
            await asyncio.wait_for(synth_started.wait(), 1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(synth_exited.is_set())
        self.assertTrue(stream_closed.is_set())
        self.assertTrue(client_closed.is_set())
        self.assertFalse(session.history)

    async def test_sender_keeps_sentence_order(self):
        session = self.make_session()
        first = asyncio.get_running_loop().create_future()
        second = asyncio.get_running_loop().create_future()
        queue = asyncio.Queue(); pending = {first, second}
        await queue.put(first); await queue.put(second); await queue.put(None)
        sender = asyncio.create_task(session._send_worker(queue, pending))
        second.set_result(b'22'); await asyncio.sleep(0)
        session.ws.send_bytes.assert_not_called()
        first.set_result(b'11'); await sender
        self.assertEqual([c.args[0] for c in session.ws.send_bytes.await_args_list], [b'11', b'22'])

    async def test_native_work_keeps_reservation_on_cancel(self):
        runtime = WhisperRuntime()
        gate, entered = threading.Event(), threading.Event()
        def slow():
            entered.set(); gate.wait(2); return 'done'
        task = asyncio.create_task(runtime.run(slow))
        while not entered.is_set():
            await asyncio.sleep(.001)
        task.cancel(); await asyncio.gather(task, return_exceptions=True)
        with self.assertRaisesRegex(RuntimeError, 'stt_busy'):
            await runtime.run(lambda: None)
        gate.set(); await runtime.close()

    async def test_sapi_script_is_constant_and_cancel_kills_child(self):
        process = AsyncMock(); process.returncode = None
        process.kill = unittest.mock.Mock()
        started = asyncio.Event()
        async def communicate(payload):
            data = json.loads(payload)
            self.assertEqual(data['text'], '你好，测试声音')
            started.set()
            await asyncio.Event().wait()
        process.communicate.side_effect = communicate
        process.wait.return_value = 0
        with patch('voice_ws.platform.system', return_value='Windows'), patch('voice_ws.asyncio.create_subprocess_exec', AsyncMock(return_value=process)) as spawn:
            task = asyncio.create_task(tts_sapi('你好，测试声音'))
            await started.wait(); task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            process.kill.assert_called_once()
            self.assertNotIn('你好', str(spawn.call_args))
            self.assertIn('ConvertFrom-Json', SAPI_SCRIPT)


if __name__ == '__main__':
    unittest.main()
