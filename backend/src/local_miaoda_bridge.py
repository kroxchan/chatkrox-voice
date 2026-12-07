"""Lightweight entry point. VOICE_TRANSPORT=livekit|ws|both (default livekit).
WS-only never imports LiveKit, AgentSession, Silero or loads a speech model at
startup. Both routes share one model instance and one call capacity pool.
"""
import argparse
import asyncio
import os
import platform
from aiohttp import web
from bridge_config import BridgeConfig
from bridge_security import make_security
from voice_resources import CallPool, WhisperRuntime
from minimax_common import query_voices, ProviderError, BASES


async def create_app(config=None):
    config = config or BridgeConfig.from_env()
    app = web.Application(client_max_size=49152, middlewares=[make_security(config)])
    pool, runtime = CallPool(config.max_calls), WhisperRuntime()
    app['voice_config'], app['call_pool'], app['whisper_runtime'] = config, pool, runtime
    app['voice_sockets'] = set()
    query_lock = asyncio.Lock()

    async def health(request):
        providers = ['minimax']
        if config.ws_enabled:
            providers.append('fast')
        if config.livekit_enabled and not config.public and platform.system() == 'Darwin':
            providers.append('mac')
        return web.json_response({'ok': True, 'mode': 'public' if config.public else 'local',
                                  'transport': config.transport, 'ttsProviders': providers,
                                  'activeCalls': pool.count, 'maxCalls': config.max_calls})

    async def voices(request):
        if query_lock.locked():
            return web.json_response({'error': 'minimax_query_busy'}, status=429)
        try:
            settings = await request.json()
            if not isinstance(settings, dict):
                raise ValueError()
            key, region = settings.get('minimaxKey', ''), settings.get('minimaxRegion', 'cn')
            if not isinstance(key, str) or not 16 <= len(key) <= 8192 or any(c.isspace() or ord(c) < 32 for c in key):
                return web.json_response({'error': 'minimax_key_missing'}, status=400)
            if not isinstance(region, str) or region not in BASES:
                return web.json_response({'error': 'minimax_parameters_invalid'}, status=400)
        except (ValueError, web.HTTPBadRequest):
            return web.json_response({'error': 'invalid_request'}, status=400)
        async with query_lock:
            try:
                result = await query_voices(key, region)
            except ProviderError as error:
                return web.json_response({'error': error.code}, status=502)
            return web.json_response({'voices': result})

    app.router.add_get('/health', health)
    app.router.add_options('/health', health)
    app.router.add_post('/minimax/voices', voices)
    app.router.add_options('/minimax/voices', voices)
    async def stop_sockets(app):
        await asyncio.gather(*(ws.close(code=1001, message=b'server_shutdown')
                              for ws in list(app['voice_sockets'])), return_exceptions=True)
    async def close_runtime(app):
        await runtime.close()
    app.on_shutdown.append(stop_sockets)
    app.on_cleanup.append(close_runtime)
    try:
        if config.livekit_enabled:
            from livekit_bridge import mount_livekit
            await mount_livekit(app, config, runtime, pool)
        if config.ws_enabled:
            from voice_ws import voice_handler
            app.router.add_get('/voice', voice_handler)
    except BaseException:
        await runtime.close()
        raise
    return app


async def run(config=None):
    app = await create_app(config)
    config = app['voice_config']
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, config.listen, config.port).start()
        print('Voice bridge ready; transport:', config.transport, '; exposure:',
              'public' if config.public else 'local', flush=True)
        if config.runtime_seconds > 0:
            await asyncio.sleep(config.runtime_seconds)
        else:
            await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['livekit', 'ws', 'both'], help='Overrides VOICE_TRANSPORT')
    args = parser.parse_args()
    if args.mode:
        os.environ['VOICE_TRANSPORT'] = args.mode
    asyncio.run(run())
