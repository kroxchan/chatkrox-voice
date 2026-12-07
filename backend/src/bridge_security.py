"""Exact browser origins, explicit host authorities and shared request budget."""
import secrets
import time
from collections import deque
from aiohttp import web
from bridge_config import origin, host_authority


def make_security(config):
    budget = deque()
    allowed = [host_authority(v) for v in (config.host, *config.extra_hosts)]
    origins = set(config.allowed_origins or (config.origin,))

    @web.middleware
    async def security(request, handler):
        supplied_origin = request.headers.get('Origin')
        upgrade = request.path == '/voice' and request.headers.get('Upgrade', '').lower() == 'websocket'
        try:
            host, port = host_authority(request.host)
            if not any(host == h and (p is None or port == p) for h, p in allowed):
                raise ValueError('host_denied')
            if supplied_origin is not None and origin(supplied_origin) not in origins:
                raise ValueError('origin_denied')
            # Non-browser HTTP clients may omit Origin, but still need Bearer.
            # WS has no Authorization header: require Origin plus first-frame auth.
            if upgrade and supplied_origin is None:
                raise ValueError('origin_required')
        except (ValueError, TypeError):
            return web.json_response({'error': 'origin_or_host_denied'}, status=403)
        headers = {'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                   'Access-Control-Allow-Headers': 'Content-Type, Authorization',
                   'Access-Control-Allow-Private-Network': 'true',
                   'Cache-Control': 'no-store', 'Vary': 'Origin'}
        if supplied_origin is not None:
            headers['Access-Control-Allow-Origin'] = supplied_origin
        now = time.monotonic()
        while budget and now - budget[0] >= 60:
            budget.popleft()
        if len(budget) >= 60:
            return web.json_response({'error': 'backend_rate_limit'}, status=429, headers=headers)
        budget.append(now)
        if request.method == 'OPTIONS':
            return web.Response(status=204, headers=headers)
        if config.public and not upgrade:
            supplied = request.headers.get('Authorization', '')
            if not secrets.compare_digest(supplied.encode(), ('Bearer ' + config.access_key).encode()):
                return web.json_response({'error': 'access_key_rejected'}, status=401, headers=headers)
        # WebSocket headers must be attached before prepare(), not after closing.
        request['cors_headers'] = headers
        try:
            response = await handler(request)
        except web.HTTPException as error:
            response = web.json_response({'error': 'invalid_request'}, status=error.status)
        if not response.prepared:
            response.headers.update(headers)
        return response
    return security
