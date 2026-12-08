"""Exact Origin/Host, bearer authentication, and bounded request budget.

Host and Origin are compared on hostname only: the public entry can be reached
on a non-standard port (Sakura frp tunnel), so the port must not break matching.
"""
import os
import secrets
import time
from collections import deque
from urllib.parse import urlsplit

from aiohttp import web


def _allowed_origins(config):
    """Browser origins allowed to call this backend (CORS + WebSocket)."""
    allowed = set()
    base = urlsplit('//' + config.host).hostname
    if base:
        allowed.add(base)
    # the configured single origin (VOICE_ALLOWED_ORIGIN) is always allowed
    for item in (getattr(config, 'origin', '') or '').split(','):
        item = item.strip().lower()
        if item:
            allowed.add(urlsplit(item).hostname if '://' in item else item)
    for item in os.getenv('VOICE_ALLOWED_ORIGINS', '').split(','):
        item = item.strip().lower()
        if not item:
            continue
        allowed.add(urlsplit(item).hostname if '://' in item else item)
    return allowed


def _allowed_hosts(config):
    allowed = {urlsplit('//' + config.host).hostname or config.host}
    extra = os.getenv('VOICE_EXTRA_HOSTS', '')
    for item in extra.split(','):
        item = item.strip().lower()
        if item:
            allowed.add(item)
    return allowed


def make_security(config):
    budget = deque()
    allowed = _allowed_hosts(config)
    origins = _allowed_origins(config)

    @web.middleware
    async def security(request, handler):
        headers = {'Access-Control-Allow-Origin': request.headers.get('Origin') or config.origin,
                   'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                   'Access-Control-Allow-Headers': 'Content-Type, Authorization',
                   'Access-Control-Allow-Private-Network': 'true',
                   'Cache-Control': 'no-store', 'Vary': 'Origin'}
        host = (urlsplit('//' + (request.host or '')).hostname or '').lower()
        if host not in allowed:
            return web.json_response({'error': 'origin_or_host_denied'}, status=403)
        origin = request.headers.get('Origin')
        if origin is not None:
            parsed = urlsplit(origin)
            if parsed.scheme not in ('https', 'http') or parsed.hostname not in origins:
                return web.json_response({'error': 'origin_or_host_denied'}, status=403)
        if request.method == 'OPTIONS':
            return web.Response(status=204, headers=headers)
        # WebSocket upgrade cannot carry an Authorization header from the browser;
        # /voice authenticates with the access key in its first message instead.
        if request.path == '/voice' and request.headers.get('Upgrade', '').lower() == 'websocket':
            response = await handler(request)
            response.headers.update(headers)
            return response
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
