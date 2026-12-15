"""Chatkrox device protocol v1: bootstrap, bind page, and the voice WebSocket.

The browser path (/voice, PCM, /activate) is untouched. This module adds:

    POST /chatkrox/v1/device/bootstrap/         device registration + code / config
    POST /chatkrox/bind                         web binding: activation code + 6 digits
    GET  /chatkrox/bind                         the binding page
    POST /chatkrox/v1/device/bootstrap/activate  compatibility entry (no challenge)
    GET  /chatkrox/v1/voice/                     device WebSocket (raw Opus, 60 ms)

Identity is Device-Id (MAC) + Client-Id (UUID) + X-Device-Secret (64 hex). The
secret is sent only over HTTPS and stored as a hash. The six-digit code is single
use and expires; a device token is issued per device and never logged.
"""
import asyncio
import io
import json
import os
import secrets
import time

from aiohttp import web

import accounts
import devices
import voice_ws

BIND_PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'device_bind.html')

# --- simple per-IP failure limiter for /chatkrox/bind ---------------------
_bind_failures = {}
BIND_FAIL_LIMIT = 20
BIND_FAIL_WINDOW = 600


def _too_many_failures(ip):
    now = time.time()
    entries = [t for t in _bind_failures.get(ip, []) if now - t < BIND_FAIL_WINDOW]
    _bind_failures[ip] = entries
    return len(entries) >= BIND_FAIL_LIMIT


def _record_failure(ip):
    _bind_failures.setdefault(ip, []).append(time.time())


def _identity_headers(request):
    device_id = request.headers.get('Device-Id', '')
    client_id = request.headers.get('Client-Id', '')
    secret = request.headers.get('X-Device-Secret', '')
    return device_id, client_id, secret


def _server_time():
    return {'timestamp': int(time.time() * 1000), 'timezone_offset': 0}


async def bootstrap_handler(request):
    """OTA/poll entry: unbound -> activation code; bound -> websocket config."""
    device_id, client_id, secret = _identity_headers(request)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        record = devices.ensure_identity(device_id, client_id, secret)
    except ValueError:
        return web.json_response({'error': 'bad_identity'}, status=400)
    except PermissionError:
        return web.json_response({'error': 'identity_mismatch'}, status=403)

    app_info = payload.get('application') if isinstance(payload.get('application'), dict) else {}
    firmware_version = str(app_info.get('version', ''))[:64]
    host = request.host
    firmware = {'version': firmware_version, 'url': ''}

    if record.get('account'):
        url = f"wss://{host}/chatkrox/v1/voice/"
        return web.json_response({
            'websocket': {'url': url, 'token': record['token'], 'version': 1},
            'server_time': _server_time(),
            'firmware': firmware,
        })

    code = devices.pending_code(record['device_id'])
    return web.json_response({
        'activation': {
            'code': code,
            'message': f'打开绑定页\n{host}/chatkrox/bind\n输入激活码与设备码',
            'timeout_ms': 3000,
        },
        'server_time': _server_time(),
        'firmware': firmware,
    })


async def activate_compat_handler(request):
    """Old firmware calls the bootstrap URL + 'activate'. Same identity checks."""
    device_id, client_id, secret = _identity_headers(request)
    try:
        record = devices.ensure_identity(device_id, client_id, secret)
    except ValueError:
        return web.json_response({'error': 'bad_identity'}, status=400)
    except PermissionError:
        return web.json_response({'error': 'identity_mismatch'}, status=403)
    if record.get('account'):
        return web.json_response({})
    return web.json_response({'message': 'waiting'}, status=202)


async def bind_page_handler(request):
    try:
        page = io.open(BIND_PAGE, encoding='utf-8').read()
    except OSError:
        page = '<!doctype html><meta charset="utf-8"><h1>绑定页缺失</h1>'
    return web.Response(text=page, content_type='text/html')


async def bind_handler(request):
    """Web binding: existing activation code + the six digits shown on the device."""
    ip = (request.remote or '') or 'unknown'
    if _too_many_failures(ip):
        return web.json_response({'ok': False, 'error': 'too many attempts'}, status=429)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        _record_failure(ip)
        return web.json_response({'ok': False, 'error': 'invalid request'}, status=400)

    raw_code = payload.get('activation_code', '')
    device_code = str(payload.get('device_code', '') or '').strip()
    code = voice_ws.normalize_code(raw_code)
    valid = {voice_ws.normalize_code(entry) for entry in voice_ws.valid_activation_codes()}
    if not code or code not in valid:
        _record_failure(ip)
        return web.json_response({'ok': False, 'error': 'invalid activation code'}, status=403)
    if len(device_code) != 6 or not device_code.isdigit():
        _record_failure(ip)
        return web.json_response({'ok': False, 'error': 'invalid device code'}, status=400)

    account_id = accounts.ensure_account(code)
    record = devices.bind_by_code(device_code, account_id)
    if record is None:
        _record_failure(ip)
        return web.json_response({'ok': False, 'error': 'device code expired or not found'}, status=404)
    return web.json_response({'ok': True, 'device': record.get('device_id', ''),
                              'message': '绑定成功，设备会自动连上'})


class DeviceSession(voice_ws.Session):
    """A Session that emits the device protocol instead of the browser events."""

    def __init__(self, ws, config):
        super().__init__(ws, config)
        self.device_session_id = ''
        self._tts_started = False
        self.device_error = ''
        self._pending_thinking = False

    async def _dev_send(self, payload):
        payload['session_id'] = self.device_session_id
        await self.ws.send_str(json.dumps(payload, ensure_ascii=False))

    async def send_event(self, **payload):
        kind = payload.get('type')
        if kind == 'final':
            await self._dev_send({'type': 'stt', 'text': str(payload.get('text', ''))})
            if self._pending_thinking:
                self._pending_thinking = False
                await self._dev_send({'type': 'llm', 'emotion': 'thinking'})
        elif kind == 'state':
            state = payload.get('state')
            if state == 'thinking':
                # hold it until the stt event so the device shows the transcript first
                self._pending_thinking = True
            elif state == 'speaking' and not self._tts_started:
                self._tts_started = True
                await self._dev_send({'type': 'tts', 'state': 'start'})
        elif kind == 'assistant_delta':
            text = str(payload.get('text', ''))
            if text:
                await self._dev_send({'type': 'tts', 'state': 'sentence_start', 'text': text})
        elif kind == 'error':
            detail = str(payload.get('detail') or payload.get('code') or 'error')[:200]
            await self._dev_send({'type': 'tts', 'state': 'start'})
            await self._dev_send({'type': 'tts', 'state': 'sentence_start', 'text': detail})
            await self._dev_send({'type': 'tts', 'state': 'stop'})
            if payload.get('code') in ('daily_limit', 'trial_expired'):
                self.device_error = str(payload.get('code'))
        # notice / ready / pong have no device handler

    async def reply(self, text: str):
        gen = self.generation
        self._tts_started = False
        try:
            await super().reply(text)
        finally:
            if self._tts_started and gen == self.generation and not self.aborted:
                self._tts_started = False
                try:
                    await self._dev_send({'type': 'tts', 'state': 'stop'})
                except Exception:  # noqa: BLE001
                    pass


def _device_preset():
    preset_file = os.getenv('VOICE_PRESET_FILE', 'D:/livekit-voice/deploy/preset.json')
    try:
        with open(preset_file, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


async def device_voice_handler(request):
    """Raw Opus WebSocket: one complete packet per binary message, 60 ms frames."""
    token = request.headers.get('Authorization', '')
    token = token[7:].strip() if token.lower().startswith('bearer ') else ''
    device_id, client_id, _ = _identity_headers(request)
    record = devices.by_token(token, devices.normalize_mac(device_id),
                              devices.normalize_client_id(client_id))
    if not record or not record.get('account'):
        return web.json_response({'error': 'device_not_authorized'}, status=403)

    account_id = record['account']
    preset = _device_preset()
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=64 * 1024)
    await ws.prepare(request)
    session = DeviceSession(ws, request.app['voice_config'])
    session.account = account_id
    deepseek_key, minimax_key = voice_ws.resolve_account_keys(account_id)
    session.deepseek_key = deepseek_key
    session.minimax_key = minimax_key
    session.tavily_key = voice_ws.resolve_tavily_key(account_id)
    session.region = 'cn'
    session.model = str(preset.get('model', 'speech-2.8-turbo'))[:40]
    session.voice = accounts.account_voice(account_id) or str(preset.get('voice', ''))[:200]
    session.deepseek_model = str(os.getenv('DEEPSEEK_MODEL', 'deepseek-chat'))
    session.tts_engine = 'minimax' if preset.get('engine') == 'minimax' else 'fast'
    # stable per-device session so history survives reconnects
    session.device_session_id = 'dev_' + record['device_id'].replace(':', '')
    session.session_id = session.device_session_id
    session.history = voice_ws.load_history(session.session_id)
    session.memory_facts = voice_ws.load_memory_facts(account_id)
    session.audio_format = 'opus'
    session.reset_buffer()

    manual_mode = False
    manual_buf = bytearray()
    listening = False
    hello_done = False

    async def start_segment(pcm):
        if session.worker and not session.worker.done():
            session.aborted = True
            session.worker.cancel()
        session.worker = asyncio.create_task(session.handle_segment(pcm))

    try:
        async for message in ws:
            if message.type == web.WSMsgType.TEXT:
                try:
                    payload = json.loads(message.data)
                except ValueError:
                    continue
                kind = payload.get('type')
                if kind == 'hello':
                    params = payload.get('audio_params') if isinstance(payload.get('audio_params'), dict) else {}
                    if params.get('format') not in (None, 'opus'):
                        await ws.close(code=1003, message=b'unsupported_audio')
                        break
                    hello_done = True
                    await ws.send_str(json.dumps({
                        'type': 'hello', 'version': 1, 'transport': 'websocket',
                        'session_id': session.device_session_id,
                        'audio_params': {'format': 'opus', 'sample_rate': 24000,
                                         'channels': 1, 'frame_duration': 60},
                    }, ensure_ascii=False))
                elif kind == 'listen':
                    state = payload.get('state')
                    mode = payload.get('mode')
                    if state == 'start':
                        if mode == 'manual':
                            manual_mode = True
                            manual_buf.clear()
                        listening = True
                        session.aborted = False
                        session.reset_buffer()
                    elif state == 'stop':
                        listening = False
                        if manual_mode:
                            manual_mode = False
                            if len(manual_buf) >= voice_ws.MIN_SPEECH_S * voice_ws.SR_IN * 2:
                                pcm = bytes(manual_buf)
                                manual_buf.clear()
                                await start_segment(pcm)
                            else:
                                manual_buf.clear()
                        else:
                            if session.segment.size:
                                segment = session._close_segment()
                                if segment:
                                    await start_segment(segment)
                    elif state == 'detect':
                        # wake word: reset buffers, never treat it as a question
                        session.reset_buffer()
                elif kind == 'abort':
                    session.abort_turn()
                    manual_buf.clear()
                    listening = False
                elif kind == 'goodbye':
                    try:
                        await ws.close()
                    except Exception:  # noqa: BLE001
                        pass
                    break
            elif message.type == web.WSMsgType.BINARY:
                if not hello_done or not listening:
                    continue
                pcm = session._decode_opus(message.data)
                if not pcm:
                    continue
                if manual_mode:
                    manual_buf.extend(pcm)
                    if len(manual_buf) > voice_ws.SR_IN * 2 * 30:
                        del manual_buf[:-voice_ws.SR_IN * 2 * 30]
                else:
                    segment = session.feed(pcm)
                    if segment:
                        await start_segment(segment)
            elif message.type == web.WSMsgType.ERROR:
                break
    finally:
        session.abort_turn()
        if session.worker and not session.worker.done():
            session.worker.cancel()
        voice_ws.save_history(session.session_id, session.history)
    return ws
