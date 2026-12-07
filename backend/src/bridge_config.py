"""Fail-closed runtime settings for loopback and direct-public deployments."""
import ipaddress
import os
from dataclasses import dataclass
from urllib.parse import urlsplit


def origin(value, *, public=False):
    parsed = urlsplit(value)
    if (parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username
            or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError('invalid_origin')
    if public and parsed.scheme != 'https':
        raise ValueError('public_origin_requires_https')
    return value.rstrip('/')


@dataclass(frozen=True)
class BridgeConfig:
    public: bool
    origin: str
    host: str
    port: int
    listen: str
    rtc_internal: str
    rtc_public: str
    access_key: str
    max_calls: int
    call_seconds: int
    runtime_seconds: int

    @classmethod
    def from_env(cls, env=None):
        e = os.environ if env is None else env
        public = e.get('VOICE_PUBLIC_MODE', '0') == '1'
        port = int(e.get('VOICE_PORT', '18787'))
        host = e.get('VOICE_API_HOST', f'127.0.0.1:{port}')
        allowed = origin(e.get('VOICE_ALLOWED_ORIGIN', 'http://127.0.0.1:5173'), public=public)
        internal = e.get('LIVEKIT_INTERNAL_URL', 'ws://127.0.0.1:7880')
        external = e.get('LIVEKIT_PUBLIC_URL', internal)
        access = e.get('VOICE_ACCESS_KEY', '')
        calls = int(e.get('VOICE_MAX_CALLS', '1'))
        seconds = int(e.get('VOICE_CALL_SECONDS', '3600'))
        runtime = int(e.get('LOCAL_VOICE_LIMIT', '28800'))
        if not 1 <= port <= 65535 or not 1 <= calls <= 16 or not 60 <= seconds <= 3600:
            raise ValueError('invalid_runtime_limits')
        if public:
            p = urlsplit(external)
            if p.scheme != 'wss' or not p.hostname or p.username or p.password or p.path not in ('', '/') or p.query or p.fragment:
                raise ValueError('public_livekit_requires_wss')
            if len(access) < 32 or len(access) > 256 or any(c.isspace() for c in access):
                raise ValueError('public_access_key_required')
            if not host or '/' in host or '@' in host or host.startswith(('127.', 'localhost')):
                raise ValueError('public_api_host_required')
        return cls(public, allowed, host.lower(), port, '127.0.0.1', internal, external,
                   access, calls, seconds, runtime)


def validate_public_ip(value):
    address = ipaddress.ip_address(value)
    if address.version != 4 or not address.is_global:
        raise ValueError('A directly reachable public IPv4 is required; a Cloudflare edge IP is not the origin IP.')
    return str(address)
