"""Native Windows supervisor for direct-public LiveKit + Caddy + Python Agent.
This does not install/configure tunnels, router rules, Windows Firewall, or services.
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
    if value.endswith('.example.com') or value.endswith('.example') or value.endswith('.trycloudflare.com'):
        raise ValueError('Replace placeholder domains with your direct-public DNS hostnames.')
    return value.lower()


def prepare(settings):
    api_host = hostname(settings['api_host'])
    rtc_host = hostname(settings['rtc_host'])
    if api_host == rtc_host:
        raise ValueError('Use separate API and RTC hostnames.')
    ip = validate_public_ip(settings['public_ipv4'])
    allowed = origin(settings['allowed_origin'], public=True)
    env = os.environ.copy()
    env.update({'VOICE_PUBLIC_MODE':'1', 'VOICE_ALLOWED_ORIGIN':allowed,
                'VOICE_API_HOST':api_host, 'LIVEKIT_PUBLIC_URL':'wss://' + rtc_host,
                'LIVEKIT_INTERNAL_URL':'ws://127.0.0.1:7880', 'VOICE_ACCESS_KEY':settings['access_key'],
                'VOICE_MAX_CALLS':str(settings.get('max_calls', 1)), 'LOCAL_VOICE_LIMIT':'0',
                'VOICE_CALL_SECONDS':str(settings.get('call_seconds', 3600)),
                'WHISPER_MODEL':str(ROOT / 'whisper-base'), 'LOCAL_LIVEKIT_KEY':'voice-server',
                'LOCAL_LIVEKIT_SECRET':secrets.token_hex(32)})
    BridgeConfig.from_env(env)
    livekit = {'port':7880, 'rtc':{'tcp_port':7881, 'udp_port':7882,
               'use_external_ip':False, 'node_ip':ip, 'advertise_internal_ip':True,
               'enable_loopback_candidate':True}, 'logging':{'level':'error'},
               'room':{'empty_timeout':30, 'departure_timeout':5, 'max_participants':2}}
    caddy = f'''{api_host} {{
    @allowed path /token /minimax/voices /health
    handle @allowed {{
        reverse_proxy 127.0.0.1:18787
    }}
    handle {{
        respond 404
    }}
}}
{rtc_host} {{
    reverse_proxy 127.0.0.1:7880
}}
'''
    return env, livekit, caddy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=str(ROOT / 'windows.private.json'))
    parser.add_argument('--init', action='store_true')
    args = parser.parse_args()
    path = Path(args.config).resolve()
    if args.init:
        if path.exists():
            raise SystemExit('Config already exists; refusing to overwrite it.')
        if not path.parent.is_dir():raise SystemExit('Configuration parent directory does not exist.')
        settings = {'api_host':'voice-api.example.com', 'rtc_host':'voice-rtc.example.com',
                    'public_ipv4':'REPLACE_WITH_YOUR_ORIGIN_PUBLIC_IPV4',
                    'allowed_origin':'https://YOUR_MIAODA_HOST.example',
                    'access_key':secrets.token_urlsafe(32), 'max_calls':1, 'call_seconds':3600}
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding='utf-8')
        print('Created private config. Edit its domains, origin IP, and allowed_origin. Keep access_key private.')
        return
    if platform.system() != 'Windows':
        raise SystemExit('This launcher requires native Windows; Mac start.command is unchanged.')
    settings = json.loads(path.read_text(encoding='utf-8-sig'))
    env, livekit_config, caddy_config = prepare(settings)
    lk = ROOT / 'tools' / 'livekit-server.exe'
    caddy = ROOT / 'tools' / 'caddy.exe'
    python = ROOT / '.venv' / 'Scripts' / 'python.exe'
    for file in [lk, caddy, python, ROOT / 'whisper-base' / 'model.bin']:
        if not file.is_file():
            raise SystemExit('Missing prerequisite: ' + file.name + '. See docs/windows-public.md.')
    import socket
    for port in [7880,7881,18787,80,443]:
        with socket.socket() as sock:
            sock.settimeout(.2)
            if sock.connect_ex(('127.0.0.1',port)) == 0:
                raise SystemExit(f'Port {port} is occupied. No existing process was stopped.')
    RUNTIME.mkdir(exist_ok=True)
    caddy_file = RUNTIME / 'Caddyfile'
    caddy_file.write_text(caddy_config, encoding='utf-8')
    env['LIVEKIT_KEYS'] = env['LOCAL_LIVEKIT_KEY'] + ': ' + env['LOCAL_LIVEKIT_SECRET']
    children = []
    try:
        children.append(subprocess.Popen([str(lk),'--bind','0.0.0.0','--config-body',json.dumps(livekit_config)],cwd=ROOT,env=env))
        for _ in range(40):
            if children[0].poll() is not None:
                raise RuntimeError('LiveKit exited during startup.')
            try:
                urllib.request.urlopen('http://127.0.0.1:7880/',timeout=.5).close()
                break
            except OSError:
                time.sleep(.25)
        else:
            raise RuntimeError('LiveKit did not become ready.')
        children.append(subprocess.Popen([str(python),str(ROOT/'src'/'local_miaoda_bridge.py')],cwd=ROOT,env=env))
        children.append(subprocess.Popen([str(caddy),'run','--config',str(caddy_file),'--adapter','caddyfile'],cwd=ROOT,env=env))
        print('Started Windows public backend. HTTPS certificates and external media connectivity still require verification.')
        print('Keep this window open. Ctrl+C stops these child processes. No Windows service or firewall rule was installed.')
        while all(p.poll() is None for p in children):
            time.sleep(1)
        raise RuntimeError('A backend component exited; stopping this launcher\'s remaining children.')
    except KeyboardInterrupt:
        pass
    finally:
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
        for p in children:
            try:p.wait(timeout=10)
            except subprocess.TimeoutExpired:p.kill();p.wait()


if __name__ == '__main__':
    main()
