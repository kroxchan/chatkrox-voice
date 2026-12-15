"""Exact Origin/Host matching, bearer authentication, and a bounded request budget.

Host and Origin are compared **verbatim** (port and scheme included) against
explicit allowlists. That keeps a tunnel entry such as ``chatkrox.top:34173``
working while still rejecting a different port or scheme.
"""
import os
import secrets
import time
from collections import deque
from urllib.parse import urlsplit

from aiohttp import web


def _allowed_hosts(config):
    """Host header values we accept. A host without a port also matches its
    bare form; a host configured *with* a port matches only that port."""
    allowed = {config.host.lower()}
    base = urlsplit('//' + config.host).hostname
    if base and ':' not in config.host:
        allowed.add(base.lower())
    for item in getattr(config, 'extra_hosts', ()) or ():
        item = item.strip().lower()
        if item:
            allowed.add(item)
    for item in os.getenv('VOICE_EXTRA_HOSTS', '').split(','):
        item = item.strip().lower()
        if item:
            allowed.add(item)
    return allowed


def _allowed_origins(config):
    """Browser origins accepted for CORS and for the WebSocket handshake."""
    allowed = set()
    for item in (getattr(config, 'origin', '') or '').split(','):
        item = item.strip().lower().rstrip('/')
        if item:
            allowed.add(item)
    for item in getattr(config, 'allowed_origins', ()) or ():
        item = str(item).strip().lower().rstrip('/')
        if item:
            allowed.add(item)
    for item in os.getenv('VOICE_ALLOWED_ORIGINS', '').split(','):
        item = item.strip().lower().rstrip('/')
        if item:
            allowed.add(item)
    return allowed


def make_security(config):
    budget = deque()
    hosts = _allowed_hosts(config)
    origins = _allowed_origins(config)

    @web.middleware
    async def security(request, handler):
        headers = {'Access-Control-Allow-Origin': request.headers.get('Origin') or config.origin,
                   'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                   'Access-Control-Allow-Headers': 'Content-Type, Authorization, Device-Id, Client-Id, X-Device-Secret, Protocol-Version',
                   'Access-Control-Allow-Private-Network': 'true',
                   'Cache-Control': 'no-store', 'Vary': 'Origin'}
        if (request.host or '').lower() not in hosts:
            return web.json_response({'error': 'origin_or_host_denied'}, status=403)
        origin = request.headers.get('Origin')
        if origin is not None and origin.strip().lower().rstrip('/') not in origins:
            return web.json_response({'error': 'origin_or_host_denied'}, status=403)
        if request.method == 'OPTIONS':
            return web.Response(status=204, headers=headers)
        # WebSocket upgrade cannot carry an Authorization header from the browser;
        # /voice authenticates with the access key in its first message instead.
        if request.path == '/activate':
            response = await handler(request)
            response.headers.update(headers)
            return response
        if request.path == '/voice' and request.headers.get('Upgrade', '').lower() == 'websocket':
            response = await handler(request)
            response.headers.update(headers)
            return response
        # Device traffic authenticates itself (device token or device secret), not the
        # browser access key. It still passes through the same rate budget below.
        device_path = request.path.startswith('/chatkrox/')
        if device_path and request.headers.get('Upgrade', '').lower() == 'websocket':
            response = await handler(request)
            response.headers.update(headers)
            return response
        now = time.monotonic()
        while budget and now - budget[0] >= 60:
            budget.popleft()
        if len(budget) >= 60:
            return web.json_response({'error': 'backend_rate_limit'}, status=429, headers=headers)
        budget.append(now)
        if config.public and not device_path:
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
