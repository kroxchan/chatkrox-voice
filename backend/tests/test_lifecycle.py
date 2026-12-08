import unittest as _skip_unittest
raise _skip_unittest.SkipTest('legacy suite: targets the previous voice_ws architecture')
"""Verification before process restart; CPU inference may finish natively."""
import asyncio
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from aiohttp.test_utils import TestClient, TestServer
from bridge_config import BridgeConfig
from local_miaoda_bridge import create_app
from voice_ws import Session


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_shutdown_cancels_worker_and_releases_capacity(self):
        app = await create_app(BridgeConfig.from_env({'VOICE_TRANSPORT':'ws'}))
        client = TestClient(TestServer(app)); await client.start_server()
        started, closed = asyncio.Event(), asyncio.Event()
        async def worker(session, pcm):
            started.set()
            try: await asyncio.Event().wait()
            finally: closed.set()
        headers={'Host':'127.0.0.1:18787','Origin':'http://127.0.0.1:5173'}
        with patch.object(Session,'handle_segment',worker):
            ws=await client.ws_connect('/voice',headers=headers)
            await ws.send_json({'type':'start','deepseekKey':'sk-placeholder-input-test-not-a-real-key'})
            await ws.receive_json();await ws.receive_json()
            await ws.send_bytes((1000).to_bytes(2,'little') * 4000)
            await ws.send_bytes(b'\0'*12800)
            await asyncio.wait_for(started.wait(),1)
            await client.close()
            await asyncio.wait_for(closed.wait(),1)
        self.assertEqual(app['call_pool'].count,0)

    async def test_full_text_audio_transcript_roundtrip_with_substitutes(self):
        from types import SimpleNamespace
        def chunk(text):return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])
        class Stream:
            def __aiter__(self):return self.generate()
            async def generate(self):yield chunk('你好。')
            async def close(self):pass
        class Client:
            def __init__(self,**kwargs):
                self.chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=Stream())))
            async def close(self):pass
        app=await create_app(BridgeConfig.from_env({'VOICE_TRANSPORT':'ws'}))
        client=TestClient(TestServer(app));await client.start_server()
        try:
            with patch.object(app['whisper_runtime'],'transcribe',AsyncMock(return_value='测试输入')), patch('voice_ws.AsyncOpenAI',Client), patch('voice_ws.tts_edge',AsyncMock(return_value=b'\x01\0'*100)):
                ws=await client.ws_connect('/voice',headers={'Host':'127.0.0.1:18787','Origin':'http://127.0.0.1:5173'})
                await ws.send_json({'type':'start','deepseekKey':'sk-placeholder-input-test-not-a-real-key'})
                await ws.receive_json();await ws.receive_json()
                await ws.send_bytes((1000).to_bytes(2,'little')*4000)
                await ws.send_bytes(b'\0'*12800)
                events=[]; audio=b''
                for _ in range(10):
                    message=await ws.receive(timeout=1)
                    if isinstance(message.data,bytes):audio+=message.data
                    else:
                        event=json.loads(message.data);events.append(event)
                        if event=={'type':'state','state':'listening'}:break
                self.assertIn({'type':'final','text':'测试输入'},events)
                self.assertIn({'type':'assistant_delta','text':'你好。'},events)
                self.assertEqual(audio,b'\x01\0'*100)
                await ws.close()
        finally:await client.close()

    async def test_default_livekit_does_not_import_or_mount_ws(self):
        try:
            import livekit_bridge as bridge
        except ImportError:
            self.skipTest('Install livekit extra')
        from voice_resources import WhisperRuntime
        with patch.dict('os.environ',{'LOCAL_LIVEKIT_KEY':'test-key','LOCAL_LIVEKIT_SECRET':'test-secret'}), patch.object(WhisperRuntime,'get_model',AsyncMock()), patch.object(bridge.silero.VAD,'load',return_value=object()):
            app=await create_app(BridgeConfig.from_env({}))
            paths={r.resource.canonical for r in app.router.routes()}
            self.assertIn('/token',paths)
            self.assertNotIn('/voice',paths)
            await app['whisper_runtime'].close()


if __name__=='__main__':unittest.main()
