"""Local HTTP tests of the real bridge handlers with model/media substitutes.
No public exposure, microphone, real API credentials, or external API calls.
"""
import asyncio
import os
import unittest
from unittest.mock import patch
from aiohttp import ClientSession
from livekit import api
import local_miaoda_bridge as bridge


class FakeRoom:
    async def connect(self, url, token):
        self.remote_participants = {}
    async def disconnect(self):pass
    def on(self, event):return lambda fn:fn


class FakeSession:
    def __init__(self, **kwargs):pass
    def on(self, event):return lambda fn:fn
    async def aclose(self):pass


class BridgeIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_handlers_capacity_keys_and_wss(self):
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        env={'VOICE_PUBLIC_MODE':'1','VOICE_ALLOWED_ORIGIN':'https://frontend.test',
             'VOICE_API_HOST':f'voice-api.test:{port}','VOICE_PORT':str(port),
             'LIVEKIT_PUBLIC_URL':'wss://voice-rtc.test','VOICE_ACCESS_KEY':'placeholder-access-code-not-real-00000',
             'VOICE_MAX_CALLS':'2','LOCAL_LIVEKIT_KEY':'test-key','LOCAL_LIVEKIT_SECRET':'test-secret-32-characters-at-least-000',
             'LOCAL_VOICE_LIMIT':'0'}
        captured=[]
        async def validate(key):captured.append(key);return None
        patches=[patch.dict(os.environ,env),patch.object(bridge,'WhisperModel',return_value=object()),
                 patch.object(bridge.silero.VAD,'load',return_value=object()),
                 patch.object(bridge,'build_llm',return_value=None),
                 patch.object(bridge,'MiniMaxTTS',side_effect=lambda **kw:bridge.MacTTS()),
                 patch.object(bridge.rtc,'Room',FakeRoom),patch.object(bridge,'AgentSession',FakeSession),
                 patch.object(bridge,'validate_deepseek',validate)]
        for p in patches:p.start()
        server=asyncio.create_task(bridge.run())
        headers={'Host':f'voice-api.test:{port}','Origin':'https://frontend.test',
                 'Authorization':'Bearer '+env['VOICE_ACCESS_KEY']}
        body={'apiKey':'sk-placeholder-input-test-not-a-real-key','ttsProvider':'minimax',
              'minimaxKey':'minimax-placeholder-input-not-real','persona':'测试角色'}
        try:
            async with ClientSession() as client:
                url=f'http://127.0.0.1:{port}'
                for _ in range(40):
                    if server.done():await server
                    try:
                        async with client.get(url+'/health',headers=headers) as r:
                            if r.status==200:break
                    except OSError:await asyncio.sleep(.05)
                else:self.fail('Bridge failed to start')
                async with client.post(url+'/token',headers={**headers,'Authorization':'Bearer wrong'},json=body) as r:
                    self.assertEqual(r.status,401)
                self.assertEqual(captured,[])
                async with client.post(url+'/token',headers=headers,json={**body,'ttsProvider':'mac'}) as r:
                    self.assertEqual((await r.json())['error'],'tts_provider_unavailable')
                for _ in range(2):
                    async with client.post(url+'/token',headers=headers,json=body) as r:
                        self.assertEqual(r.status,200)
                        d=await r.json();self.assertEqual(d['server_url'],'wss://voice-rtc.test')
                        claims=api.TokenVerifier('test-key','test-secret-32-characters-at-least-000').verify(d['participant_token'])
                        self.assertFalse(claims.video.room_admin)
                        self.assertFalse(claims.video.can_update_own_metadata)
                async with client.post(url+'/token',headers=headers,json=body) as r:
                    self.assertEqual(r.status,429)
                async with client.get(url+'/health',headers=headers) as r:
                    self.assertEqual((await r.json())['activeCalls'],2)
        finally:
            server.cancel();await asyncio.gather(server,return_exceptions=True)
            for p in reversed(patches):p.stop()


if __name__=='__main__':unittest.main()
