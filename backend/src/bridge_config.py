"""Fail-closed runtime settings shared by LiveKit and PCM WebSocket routes."""
import ipaddress
import os
from dataclasses import dataclass
from urllib.parse import urlsplit


def origin(value, *, public=False):
    if not isinstance(value, str) or any(ord(c) <= 32 for c in value):
        raise ValueError('invalid_origin')
    parsed = urlsplit(value)
    if (parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username
            or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError('invalid_origin')
    port = parsed.port  # also rejects invalid/out-of-range ports
    if public and parsed.scheme != 'https':
        raise ValueError('public_origin_requires_https')
    host = parsed.hostname.lower()
    if ':' in host:
        host = '[' + host + ']'
    suffix = '' if port is None or port == {'https': 443, 'http': 80}[parsed.scheme] else ':' + str(port)
    return parsed.scheme + '://' + host + suffix


def host_authority(value):
    """Explicit port is enforced; a bare DNS hostname allows any entry port."""
    if not isinstance(value, str) or not value or any(ord(c) <= 32 for c in value):
        raise ValueError('invalid_api_host')
    parsed = urlsplit('//' + value)
    if not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ValueError('invalid_api_host')
    return parsed.hostname.lower(), parsed.port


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
    transport: str = 'livekit'
    allowed_origins: tuple = ()
    extra_hosts: tuple = ()
    ws_auth_seconds: float = 8.0

    @property
    def livekit_enabled(self):
        return self.transport in ('livekit', 'both')

    @property
    def ws_enabled(self):
        return self.transport in ('ws', 'both')

    @classmethod
    def from_env(cls, env=None):
        e = os.environ if env is None else env
        public = e.get('VOICE_PUBLIC_MODE', '0') == '1'
        mode = e.get('VOICE_TRANSPORT', 'livekit')
        if mode not in ('livekit', 'ws', 'both'):
            raise ValueError('invalid_voice_transport')
        port = int(e.get('VOICE_PORT', '18787'))
        host = e.get('VOICE_API_HOST', f'127.0.0.1:{port}')
        hostname, _ = host_authority(host)
        allowed = origin(e.get('VOICE_ALLOWED_ORIGIN', 'http://127.0.0.1:5173'), public=public)
        origins = tuple(dict.fromkeys([allowed] + [origin(v.strip()) for v in
                        e.get('VOICE_ALLOWED_ORIGINS', '').split(',') if v.strip()]))
        extra = tuple(v.strip().lower() for v in e.get('VOICE_EXTRA_HOSTS', '').split(',') if v.strip())
        for value in extra:
            host_authority(value)
        internal = e.get('LIVEKIT_INTERNAL_URL', 'ws://127.0.0.1:7880')
        external = e.get('LIVEKIT_PUBLIC_URL', internal)
        access = e.get('VOICE_ACCESS_KEY', '')
        calls = int(e.get('VOICE_MAX_CALLS', '1'))
        seconds = int(e.get('VOICE_CALL_SECONDS', '3600'))
        runtime = int(e.get('LOCAL_VOICE_LIMIT', '28800'))
        auth_seconds = float(e.get('VOICE_WS_AUTH_SECONDS', '8'))
        if (not 1 <= port <= 65535 or not 1 <= calls <= 16 or not 60 <= seconds <= 3600
                or not 0 <= runtime <= 86400 or not .1 <= auth_seconds <= 30):
            raise ValueError('invalid_runtime_limits')
        if public:
            if mode != 'ws':
                p = urlsplit(external)
                if p.scheme != 'wss' or not p.hostname or p.username or p.password or p.path not in ('', '/') or p.query or p.fragment:
                    raise ValueError('public_livekit_requires_wss')
                _ = p.port
            if len(access) < 32 or len(access) > 256 or any(c.isspace() for c in access):
                raise ValueError('public_access_key_required')
            if hostname == 'localhost' or hostname.startswith('127.'):
                raise ValueError('public_api_host_required')
        return cls(public, allowed, host.lower(), port, '127.0.0.1', internal, external,
                   access, calls, seconds, runtime, mode, origins, extra, auth_seconds)


def validate_public_ip(value):
    address = ipaddress.ip_address(value)
    if address.version != 4 or not address.is_global:
        raise ValueError('A directly reachable public IPv4 is required; a Cloudflare edge IP is not the origin IP.')
    return str(address)
