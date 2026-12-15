"""Device registry for the Chatkrox device bootstrap flow (v1).

State is one JSON file under the deploy state directory, rewritten atomically
under a lock. A record is keyed by the device MAC plus the client UUID; the shared
secret is stored only as a hash and never logged.

Records move through two states:
  pending  -> a six-digit code is issued, valid for BIND_TTL seconds
  bound    -> an account and a per-device WS token are attached
"""
import hashlib
import io
import json
import os
import secrets
import threading
import time

STATE_DIR = r'D:\livekit-voice\deploy\state'
DEVICES = os.path.join(STATE_DIR, 'devices.json')
_LOCK = threading.RLock()

BIND_TTL = max(60, int(os.getenv('VOICE_BIND_TTL', '600')))


def _load():
    try:
        with io.open(DEVICES, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = DEVICES + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, DEVICES)


def _secret_hash(secret, device_id, client_id):
    return hashlib.sha256(f'{secret}|{device_id}|{client_id}'.encode()).hexdigest()


def normalize_mac(value):
    text = str(value or '').strip().lower().replace('-', ':')
    parts = text.split(':')
    if len(parts) == 6 and all(len(p) == 2 and all(c in '0123456789abcdef' for c in p) for p in parts):
        return text
    return ''


def normalize_client_id(value):
    text = str(value or '').strip().lower()
    if not text or len(text) > 64:
        return ''
    if not all(c in '0123456789abcdef-' for c in text):
        return ''
    return text


def normalize_secret(value):
    text = str(value or '').strip().lower()
    if len(text) != 64 or not all(c in '0123456789abcdef' for c in text):
        return ''
    return text


def ensure_identity(device_id, client_id, secret):
    """Verify an existing record or create a pending one. Raises ValueError/PermissionError."""
    mac = normalize_mac(device_id)
    cid = normalize_client_id(client_id)
    sec = normalize_secret(secret)
    if not mac or not cid or not sec:
        raise ValueError('bad_identity')
    with _LOCK:
        data = _load()
        record = data.get(mac)
        now = int(time.time())
        if record is None:
            record = {
                'device_id': mac, 'client_id': cid,
                'secret_hash': _secret_hash(sec, mac, cid),
                'account': '', 'token': '', 'bound_at': 0,
                'pending_code': '', 'pending_expires': 0,
                'created': now, 'last_seen': now,
            }
            data[mac] = record
            _save(data)
            return dict(record)
        if record.get('client_id') != cid or record.get('secret_hash') != _secret_hash(sec, mac, cid):
            raise PermissionError('identity_mismatch')
        record['last_seen'] = now
        data[mac] = record
        _save(data)
        return dict(record)


def pending_code(device_id):
    """Return a stable six-digit code for a pending device, issuing one if needed."""
    with _LOCK:
        data = _load()
        record = data.get(device_id)
        if not record:
            return ''
        now = int(time.time())
        code = str(record.get('pending_code') or '')
        expires = int(record.get('pending_expires') or 0)
        if code and expires > now:
            return code
        for _ in range(20):
            candidate = f'{secrets.randbelow(1000000):06d}'
            clash = any(
                other.get('pending_code') == candidate
                and int(other.get('pending_expires') or 0) > now
                for mac, other in data.items() if mac != device_id
            )
            if not clash:
                code = candidate
                break
        record['pending_code'] = code
        record['pending_expires'] = now + BIND_TTL
        data[device_id] = record
        _save(data)
        return code


def get(device_id):
    with _LOCK:
        record = _load().get(device_id)
        return dict(record) if record else None


def bind_by_code(code, account):
    """Attach an account to the pending device holding `code`; returns the record."""
    code = str(code or '').strip()
    if not code:
        return None
    with _LOCK:
        data = _load()
        now = int(time.time())
        target = None
        for mac, record in data.items():
            if record.get('pending_code') == code and int(record.get('pending_expires') or 0) > now:
                target = mac
                break
        if target is None:
            return None
        record = data[target]
        record['account'] = account
        record['pending_code'] = ''
        record['pending_expires'] = 0
        record['token'] = secrets.token_urlsafe(32).replace(' ', '')
        record['bound_at'] = now
        data[target] = record
        _save(data)
        return dict(record)


def by_token(token, device_id='', client_id=''):
    token = str(token or '').strip()
    if not token:
        return None
    with _LOCK:
        data = _load()
        for record in data.values():
            stored = record.get('token') or ''
            if stored and secrets.compare_digest(stored, token):
                if device_id and record.get('device_id') != device_id:
                    return None
                if client_id and record.get('client_id') != client_id:
                    return None
                return dict(record)
    return None


def unbind(device_id):
    with _LOCK:
        data = _load()
        record = data.get(device_id)
        if not record:
            return False
        record['account'] = ''
        record['token'] = ''
        record['bound_at'] = 0
        record['pending_code'] = ''
        record['pending_expires'] = 0
        data[device_id] = record
        _save(data)
        return True


def active_count():
    return sum(1 for r in _load().values() if r.get('account'))
