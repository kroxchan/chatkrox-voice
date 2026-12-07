import unittest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bridge_config import BridgeConfig
from bridge_security import make_security
from windows_server import prepare, launch_plan
from unittest.mock import patch
from dataclasses import replace

ENV = {'VOICE_PUBLIC_MODE':'1', 'VOICE_ALLOWED_ORIGIN':'https://frontend.test',
       'VOICE_API_HOST':'voice-api.test', 'LIVEKIT_PUBLIC_URL':'wss://voice-rtc.test',
       'VOICE_ACCESS_KEY':'placeholder-access-code-not-real-00000', 'VOICE_MAX_CALLS':'2'}


class PublicConfigTests(unittest.TestCase):
    def test_local_default_is_unchanged(self):
        c = BridgeConfig.from_env({})
        self.assertFalse(c.public)
        self.assertEqual(c.rtc_public, 'ws://127.0.0.1:7880')
        self.assertEqual(c.max_calls, 1)

    def test_public_fail_closed(self):
        for field,value in [('VOICE_ACCESS_KEY',''),('LIVEKIT_PUBLIC_URL','ws://voice-rtc.test'),
                            ('VOICE_ALLOWED_ORIGIN','http://frontend.test'),('VOICE_MAX_CALLS','0')]:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    BridgeConfig.from_env({**ENV,field:value})

    def test_windows_configuration_not_loopback_media(self):
        e,lk,caddy = prepare({'api_host':'voice-api.test','rtc_host':'voice-rtc.test',
                            'public_ipv4':'8.8.8.8','allowed_origin':'https://frontend.test',
                            'access_key':ENV['VOICE_ACCESS_KEY'],'max_calls':2})
        self.assertEqual(lk['rtc']['node_ip'], '8.8.8.8')
        self.assertEqual(lk['rtc']['udp_port'], 7882)
        self.assertNotIn('interfaces',lk['rtc'])
        self.assertEqual(e['LIVEKIT_PUBLIC_URL'],'wss://voice-rtc.test')
        self.assertIn('reverse_proxy 127.0.0.1:18787',caddy)
        self.assertNotIn(e['LOCAL_LIVEKIT_SECRET'],caddy)

    def test_ws_windows_plan_needs_no_rtc_host_ip_or_process(self):
        settings = {'transport':'ws', 'api_host':'voice-api.test',
                    'allowed_origin':'https://frontend.test','access_key':ENV['VOICE_ACCESS_KEY']}
        e, lk, caddy = prepare(settings)
        self.assertIsNone(lk)
        self.assertNotIn('LOCAL_LIVEKIT_SECRET',e)
        self.assertNotIn('/token',caddy)
        self.assertIn('/voice',caddy)
        commands = launch_plan(e,lk,'Caddyfile')
        self.assertEqual(len(commands),2)
        self.assertFalse(any('livekit-server.exe' in str(c) for c in commands))
        e, lk, caddy = prepare({**settings, 'rtc_host':'voice-rtc.test','public_ipv4':'8.8.8.8'}, 'both')
        self.assertIsNotNone(lk)
        self.assertIn('/token',caddy)
        self.assertIn('/voice',caddy)
        self.assertEqual(len(launch_plan(e,lk,'Caddyfile')),3)

    def test_allowlist_from_supplied_env_and_modes(self):
        c=BridgeConfig.from_env({**ENV,'VOICE_TRANSPORT':'ws','LIVEKIT_PUBLIC_URL':'',
              'VOICE_ALLOWED_ORIGINS':'https://other.test:8443,http://localhost:5173',
              'VOICE_EXTRA_HOSTS':'other-api.test:8443'})
        self.assertIn('https://frontend.test',c.allowed_origins)
        self.assertIn('https://other.test:8443',c.allowed_origins)
        self.assertEqual(c.extra_hosts,('other-api.test:8443',))
        for mode in ('', 'anything'):
            with self.assertRaises(ValueError):
                BridgeConfig.from_env({**ENV,'VOICE_TRANSPORT':mode})

    def test_placeholder_and_private_ip_rejected(self):
        for ip in ['127.0.0.1','192.168.1.2','100.64.0.1','REPLACE_WITH_YOUR_ORIGIN_PUBLIC_IPV4']:
            with self.assertRaises(ValueError):
                prepare({'api_host':'voice-api.test','rtc_host':'voice-rtc.test','public_ipv4':ip,
                         'allowed_origin':'https://frontend.test','access_key':ENV['VOICE_ACCESS_KEY']})


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application(middlewares=[make_security(BridgeConfig.from_env(ENV))])
        async def handler(request):return web.json_response({'ok':True})
        app.router.add_route('*','/token',handler)
        self.client=TestClient(TestServer(app));await self.client.start_server()
        self.headers={'Host':'voice-api.test','Origin':'https://frontend.test',
                      'Authorization':'Bearer '+ENV['VOICE_ACCESS_KEY']}

    async def asyncTearDown(self):
        await self.client.close()

    async def test_missing_access_code_rejected(self):
        r=await self.client.post('/token',headers={k:v for k,v in self.headers.items() if k!='Authorization'})
        self.assertEqual(r.status,401)
        self.assertEqual((await r.json())['error'],'access_key_rejected')

    async def test_exact_origin_and_host(self):
        for field,value in [('Host','wrong.test'),('Origin','https://wrong.test'),
                            ('Origin','http://frontend.test'),('Origin','https://frontend.test:8443'),
                            ('Origin','null'),('Origin','https://frontend.test/private')]:
            r=await self.client.post('/token',headers={**self.headers,field:value})
            self.assertEqual(r.status,403)

    async def test_preflight_and_authorized(self):
        r=await self.client.options('/token',headers={'Host':'voice-api.test','Origin':'https://frontend.test'})
        self.assertEqual(r.status,204)
        self.assertIn('Authorization',r.headers['Access-Control-Allow-Headers'])
        r=await self.client.post('/token',headers=self.headers)
        self.assertEqual(r.status,200)

    async def test_explicit_host_port_and_multiple_origin_echo(self):
        c=BridgeConfig.from_env({**ENV,'VOICE_API_HOST':'voice-api.test:8443',
                                'VOICE_ALLOWED_ORIGINS':'https://second.test:9443'})
        app=web.Application(middlewares=[make_security(c)])
        async def handler(request):return web.json_response({'ok':True})
        app.router.add_post('/token',handler)
        client=TestClient(TestServer(app));await client.start_server()
        try:
            headers={**self.headers,'Host':'voice-api.test:8443','Origin':'https://second.test:9443'}
            r=await client.post('/token',headers=headers)
            self.assertEqual(r.status,200)
            self.assertEqual(r.headers['Access-Control-Allow-Origin'],headers['Origin'])
            r=await client.post('/token',headers={**headers,'Host':'voice-api.test:443'})
            self.assertEqual(r.status,403)
            r=await client.post('/token',headers={**headers,'Origin':'https://second.test'})
            self.assertEqual(r.status,403)
        finally:await client.close()

    async def test_global_rate_budget(self):
        for _ in range(60):
            r=await self.client.post('/token',headers=self.headers);await r.read()
        r=await self.client.post('/token',headers=self.headers)
        self.assertEqual(r.status,429)


if __name__=='__main__':unittest.main()
