"""Native Windows supervisor: --mode livekit|ws|both.
No tunnels, router/firewall rules or system services are installed/configured.
"""
import argparse
import json
import os
import platform
import re
import secrets
import subprocess
import time
import urllib.request
from pathlib import Path
from bridge_config import BridgeConfig, origin, validate_public_ip

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / '.runtime'


def hostname(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?', value) or '.' not in value:
        raise ValueError('Use a DNS hostname only, without protocol/path/port.')
    if value.endswith(('.example.com', '.example', '.trycloudflare.com')):
        raise ValueError('Replace placeholder domains with your direct-public DNS hostnames.')
    return value.lower()


def prepare(settings, mode=None):
    mode = mode or settings.get('transport', 'livekit')
    if mode not in ('livekit', 'ws', 'both'):
        raise ValueError('invalid_voice_transport')
    enabled = mode != 'ws'
    api_host = hostname(settings['api_host'])
    allowed = origin(settings['allowed_origin'], public=True)
    env = os.environ.copy()
    env.update({'VOICE_PUBLIC_MODE': '1', 'VOICE_ALLOWED_ORIGIN': allowed,
                'VOICE_API_HOST': api_host, 'VOICE_ACCESS_KEY': settings['access_key'],
                'VOICE_TRANSPORT': mode, 'VOICE_PORT': '18787',
                'VOICE_MAX_CALLS': str(settings.get('max_calls', 1)), 'LOCAL_VOICE_LIMIT': '0',
                'VOICE_CALL_SECONDS': str(settings.get('call_seconds', 3600)),
                'WHISPER_MODEL': str(ROOT / 'whisper-base'),
                'VOICE_ALLOWED_ORIGINS': ','.join(settings.get('allowed_origins', [])),
                'VOICE_EXTRA_HOSTS': ','.join(settings.get('extra_hosts', []))})
    livekit, rtc_host = None, None
    if enabled:
        rtc_host = hostname(settings['rtc_host'])
        if api_host == rtc_host:
            raise ValueError('Use separate API and RTC hostnames.')
        ip = validate_public_ip(settings['public_ipv4'])
        env.update({'LIVEKIT_PUBLIC_URL': 'wss://' + rtc_host,
                    'LIVEKIT_INTERNAL_URL': 'ws://127.0.0.1:7880',
                    'LOCAL_LIVEKIT_KEY': 'voice-server', 'LOCAL_LIVEKIT_SECRET': secrets.token_hex(32)})
        livekit = {'port': 7880, 'rtc': {'tcp_port': 7881, 'udp_port': 7882,
                   'use_external_ip': False, 'node_ip': ip, 'advertise_internal_ip': True,
                   'enable_loopback_candidate': True}, 'logging': {'level': 'error'},
                   'room': {'empty_timeout': 30, 'departure_timeout': 5, 'max_participants': 2}}
    else:
        for name in ('LOCAL_LIVEKIT_KEY', 'LOCAL_LIVEKIT_SECRET', 'LIVEKIT_KEYS',
                     'LIVEKIT_PUBLIC_URL', 'LIVEKIT_INTERNAL_URL'):
            env.pop(name, None)
    BridgeConfig.from_env(env)
    routes = '/health /minimax/voices' + (' /token' if enabled else '') + (' /voice' if mode != 'livekit' else '')
    caddy = f'''{api_host} {{
    @allowed path {routes}
    handle @allowed {{
        reverse_proxy 127.0.0.1:18787
    }}
    handle {{
        respond 404
    }}
}}
'''
    if enabled:
        caddy += f'''{rtc_host} {{
    reverse_proxy 127.0.0.1:7880
}}
'''
    return env, livekit, caddy


def launch_plan(env, livekit_config, caddy_file):
    """Pure plan used by tests and launcher; no process side effects."""
    plan = []
    if livekit_config is not None:
        plan.append([str(ROOT / 'tools' / 'livekit-server.exe'), '--bind', '0.0.0.0',
                     '--config-body', json.dumps(livekit_config)])
    plan.append([str(ROOT / '.venv' / 'Scripts' / 'python.exe'), str(ROOT / 'src' / 'local_miaoda_bridge.py')])
    plan.append([str(ROOT / 'tools' / 'caddy.exe'), 'run', '--config', str(caddy_file), '--adapter', 'caddyfile'])
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=str(ROOT / 'windows.private.json'))
    parser.add_argument('--mode', choices=['livekit', 'ws', 'both'], help='Overrides config transport')
    parser.add_argument('--init', action='store_true')
    args = parser.parse_args()
    path = Path(args.config).resolve()
    if args.init:
        if path.exists():
            raise SystemExit('Config already exists; refusing to overwrite it.')
        if not path.parent.is_dir():
            raise SystemExit('Configuration parent directory does not exist.')
        mode = args.mode or 'livekit'
        settings = {'transport': mode, 'api_host': 'voice-api.example.com',
                    'allowed_origin': 'https://YOUR_MIAODA_HOST.example',
                    'allowed_origins': [], 'extra_hosts': [],
                    'access_key': secrets.token_urlsafe(32), 'max_calls': 1, 'call_seconds': 3600}
        if mode != 'ws':
            settings.update(rtc_host='voice-rtc.example.com', public_ipv4='REPLACE_WITH_YOUR_ORIGIN_PUBLIC_IPV4')
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Created private config. Edit domains and origins; keep access_key private.')
        return
    if platform.system() != 'Windows':
        raise SystemExit('This launcher requires native Windows.')
    settings = json.loads(path.read_text(encoding='utf-8-sig'))
    env, lk_config, caddy_config = prepare(settings, args.mode)
    prerequisites = [ROOT / 'tools' / 'caddy.exe', ROOT / '.venv' / 'Scripts' / 'python.exe', ROOT / 'whisper-base' / 'model.bin']
    if lk_config is not None:
        prerequisites.append(ROOT / 'tools' / 'livekit-server.exe')
    for file in prerequisites:
        if not file.is_file():
            raise SystemExit('Missing prerequisite: ' + file.name + '. See docs/windows-public.md.')
    import socket
    ports = [18787, 80, 443] + ([7880, 7881] if lk_config is not None else [])
    for port in ports:
        with socket.socket() as sock:
            sock.settimeout(.2)
            if sock.connect_ex(('127.0.0.1', port)) == 0:
                raise SystemExit(f'Port {port} is occupied. No existing process was stopped.')
    RUNTIME.mkdir(exist_ok=True)
    caddy_file = RUNTIME / 'Caddyfile'
    caddy_file.write_text(caddy_config, encoding='utf-8')
    if lk_config is not None:
        env['LIVEKIT_KEYS'] = env['LOCAL_LIVEKIT_KEY'] + ': ' + env['LOCAL_LIVEKIT_SECRET']
    children = []
    try:
        for index, command in enumerate(launch_plan(env, lk_config, caddy_file)):
            children.append(subprocess.Popen(command, cwd=ROOT, env=env))
            if lk_config is not None and index == 0:
                for _ in range(40):
                    if children[0].poll() is not None:
                        raise RuntimeError('LiveKit exited during startup.')
                    try:
                        urllib.request.urlopen('http://127.0.0.1:7880/', timeout=.5).close()
                        break
                    except OSError:
                        time.sleep(.25)
                else:
                    raise RuntimeError('LiveKit did not become ready.')
        print('Started Windows backend; transport:', env['VOICE_TRANSPORT'])
        print('HTTPS and external audio require verification. Keep window open; Ctrl+C stops only these child processes.')
        while all(p.poll() is None for p in children):
            time.sleep(1)
        raise RuntimeError('A component exited; stopping this launcher\'s remaining children.')
    except KeyboardInterrupt:
        pass
    finally:
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
        for p in children:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


if __name__ == '__main__':
    main()
