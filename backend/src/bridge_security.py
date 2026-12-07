"""Exact Origin/Host, bearer authentication, and bounded request budget."""
import secrets
import time
from collections import deque
from aiohttp import web


def make_security(config):
    budget = deque()

    @web.middleware
    async def security(request, handler):
        headers = {'Access-Control-Allow-Origin': config.origin,
                   'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                   'Access-Control-Allow-Headers': 'Content-Type, Authorization',
                   'Access-Control-Allow-Private-Network': 'true',
                   'Cache-Control': 'no-store', 'Vary': 'Origin'}
        if request.host.lower() != config.host or request.headers.get('Origin') != config.origin:
            return web.json_response({'error': 'origin_or_host_denied'}, status=403)
        if request.method == 'OPTIONS':
            return web.Response(status=204, headers=headers)
        now = time.monotonic()
        while budget and now - budget[0] >= 60:
            budget.popleft()
        if len(budget) >= 60:
            return web.json_response({'error': 'backend_rate_limit'}, status=429, headers=headers)
        budget.append(now)
        if config.public:
            supplied = request.headers.get('Authorization', '')
            expected = 'Bearer ' + config.access_key
            if not secrets.compare_digest(supplied.encode(), expected.encode()):
                return web.json_response({'error': 'access_key_rejected'}, status=401, headers=headers)
        try:
            response = await handler(request)
        except web.HTTPException as error:
            response = web.json_response({'error': 'invalid_request'}, status=error.status)
        response.headers.update(headers)
        return response
    return security
