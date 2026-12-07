import unittest
from aiohttp import web
from minimax_common import ProviderError
import minimax_common as adapter

class VoiceProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.payload={'base_resp':{'status_code':0},'voice_cloning':[{'voice_id':'test-clone','description':['测试克隆']}],
                      'system_voice':[{'voice_id':'test-system','voice_name':'测试系统声音'},{'voice_id':'test-system'}]}
        async def handler(request):
            self.assertEqual(await request.json(),{'voice_type':'all'})
            if request.headers.get('Authorization')!='Bearer placeholder-test-key':
                return web.json_response({'base_resp':{'status_code':1004}})
            return web.json_response(self.payload)
        app=web.Application();app.router.add_post('/v1/get_voice',handler)
        self.runner=web.AppRunner(app);await self.runner.setup()
        site=web.TCPSite(self.runner,'127.0.0.1',0);await site.start()
        port=self.runner.addresses[0][1]
        self.old=adapter.BASES['cn'];adapter.BASES['cn']=f'http://127.0.0.1:{port}'

    async def asyncTearDown(self):
        adapter.BASES['cn']=self.old;await self.runner.cleanup()

    async def test_list_all_and_deduplicate(self):
        result=await adapter.query_voices('placeholder-test-key')
        self.assertEqual([v['id'] for v in result],['test-clone','test-system'])
        self.assertEqual(result[0]['kind'],'cloned')

    async def test_auth_error_no_raw_payload(self):
        with self.assertRaises(ProviderError) as caught:
            await adapter.query_voices('not-a-key')
        self.assertIn('minimax_key_rejected',str(caught.exception))

    async def test_audio_hex_and_error(self):
        try:
            import minimax_tts as livekit_adapter
            from livekit.agents import APIStatusError
        except ImportError:
            self.skipTest('Install livekit extra for streaming adapter test')
        self.assertEqual(livekit_adapter.packet_audio({'data':{'audio':'0102'},'base_resp':{'status_code':0}}),b'\x01\x02')
        with self.assertRaises(APIStatusError):
            livekit_adapter.packet_audio({'base_resp':{'status_code':1004}})

if __name__=='__main__': unittest.main()
