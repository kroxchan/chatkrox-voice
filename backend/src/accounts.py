"""Accounts keyed by activation code, plus a per-account memory store.

Layout under deploy/state:
  accounts.json          {account_id: {code, created, last_seen, label}}
  memory/<account>.json  {facts: [{k, v, ts, hits}], summaries: [{ts, text}]}
  history.db             sqlite: messages(account, role, content, ts)
"""
import hashlib
import io
import json
import os
import sqlite3
import time

STATE_DIR = r'D:\livekit-voice\deploy\state'
ACCOUNTS = os.path.join(STATE_DIR, 'accounts.json')
MEMORY_DIR = os.path.join(STATE_DIR, 'memory')
HISTORY_DB = os.path.join(STATE_DIR, 'history.db')

os.makedirs(MEMORY_DIR, exist_ok=True)


def _load_json(path, default):
    try:
        with io.open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _save_json(path, data):
    tmp = path + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def account_id_for(code: str) -> str:
    """Stable, non-reversible id derived from the activation code."""
    return 'acct_' + hashlib.sha256(code.strip().encode()).hexdigest()[:12]


def ensure_account(code: str, label: str = '') -> str:
    accounts = _load_json(ACCOUNTS, {})
    aid = account_id_for(code)
    entry = accounts.get(aid)
    now = int(time.time())
    if entry is None:
        accounts[aid] = {'code_hint': code[:8] + '…', 'created': now, 'last_seen': now, 'label': label}
    else:
        entry['last_seen'] = now
        if label:
            entry['label'] = label
        accounts[aid] = entry
    _save_json(ACCOUNTS, accounts)
    return aid


def _memory_path(aid):
    return os.path.join(MEMORY_DIR, f'{aid}.json')


def load_memory(aid):
    return _load_json(_memory_path(aid), {'facts': [], 'summaries': []})


def save_memory(aid, memory):
    _save_json(_memory_path(aid), memory)


def upsert_fact(aid, key, value, source='chat'):
    """Insert or overwrite a fact by key — the de-duplication rule.

    Same key means the newer statement wins (user changed their mind), and the
    old value is kept in `prev` so a wrong overwrite can be traced.
    """
    memory = load_memory(aid)
    facts = memory.setdefault('facts', [])
    now = int(time.time())
    for item in facts:
        if item.get('k') == key:
            if item.get('v') == value:
                item['ts'] = now
                item['hits'] = int(item.get('hits', 1)) + 1
            else:
                item['prev'] = item.get('v')
                item['v'] = value
                item['ts'] = now
                item['hits'] = 1
            break
    else:
        facts.append({'k': key, 'v': value, 'ts': now, 'hits': 1, 'src': source})
    # cap: keep the most recent / most used 60 facts
    if len(facts) > 80:
        facts.sort(key=lambda f: (f.get('hits', 1), f.get('ts', 0)), reverse=True)
        memory['facts'] = facts[:80]
    save_memory(aid, memory)
    return memory


def add_summary(aid, text, limit=20):
    memory = load_memory(aid)
    summaries = memory.setdefault('summaries', [])
    summaries.append({'ts': int(time.time()), 'text': text.strip()})
    memory['summaries'] = summaries[-limit:]
    save_memory(aid, memory)


# ------------------------------------------------------------------ history db
def _db():
    conn = sqlite3.connect(HISTORY_DB, timeout=10)
    conn.execute('''CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account TEXT NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        ts INTEGER NOT NULL)''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_account_ts ON messages(account, ts)')
    return conn


def append_message(aid, role, content):
    if not content:
        return
    conn = _db()
    try:
        conn.execute('INSERT INTO messages(account, role, content, ts) VALUES(?,?,?,?)',
                     (aid, role, content, int(time.time())))
        conn.commit()
    finally:
        conn.close()


def search_history(aid, keywords, days=30, limit=6):
    """Substring search over the account's own transcript.

    Chinese has no word boundaries, so every keyword is matched with LIKE; a few
    short keywords over a personal transcript is fast enough (tens of ms) and
    avoids pulling in a tokenizer or an embedding service.
    """
    words = [w for w in (keywords or []) if w]
    if not words:
        return []
    since = int(time.time()) - days * 86400
    conn = _db()
    try:
        clauses = ' OR '.join(['content LIKE ?'] * len(words))
        params = [f'%{w}%' for w in words]
        rows = conn.execute(
            f'SELECT role, content, ts FROM messages WHERE account=? AND ts>=? AND ({clauses}) '
            f'ORDER BY ts DESC LIMIT ?', [aid, since] + params + [limit]).fetchall()
    finally:
        conn.close()
    out = []
    for role, content, ts in rows:
        stamp = time.strftime('%m-%d %H:%M', time.localtime(ts))
        out.append({'when': stamp, 'role': role, 'text': content})
    return out

DAILY_TURN_LIMIT = int(os.getenv('VOICE_DAILY_TURNS', '200'))
TIER_LIMITS = {'full': DAILY_TURN_LIMIT, 'trial': int(os.getenv('VOICE_TRIAL_TURNS', '30'))}
USAGE_DDL = "CREATE TABLE IF NOT EXISTS usage (account TEXT NOT NULL, day TEXT NOT NULL, " \
            "turns INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (account, day))"


def _today():
    return time.strftime('%Y-%m-%d', time.localtime())


def usage_today(account_id):
    conn = _db()
    try:
        conn.execute(USAGE_DDL)
        row = conn.execute('SELECT turns FROM usage WHERE account=? AND day=?',
                           (account_id, _today())).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def bump_usage(account_id):
    if not account_id:
        return 0
    conn = _db()
    try:
        conn.execute(USAGE_DDL)
        conn.execute('INSERT INTO usage(account, day, turns) VALUES(?,?,1) '
                     'ON CONFLICT(account, day) DO UPDATE SET turns = turns + 1',
                     (account_id, _today()))
        conn.commit()
        row = conn.execute('SELECT turns FROM usage WHERE account=? AND day=?',
                           (account_id, _today())).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def account_summary(account_id):
    info = _load_json(ACCOUNTS, {}).get(account_id, {})
    memory = load_memory(account_id)
    return {
        'account': account_id,
        'label': info.get('label', ''),
        'created': info.get('created', 0),
        'facts': len(memory.get('facts', [])),
        'summaries': len(memory.get('summaries', [])),
        'todayTurns': usage_today(account_id),
        'dailyLimit': DAILY_TURN_LIMIT,
    }

def account_tier(account_id):
    info = _load_json(ACCOUNTS, {}).get(account_id, {})
    return str(info.get('tier', 'full'))


def account_limit(account_id):
    return TIER_LIMITS.get(account_tier(account_id), DAILY_TURN_LIMIT)


def account_expired(account_id):
    """Trial codes can carry an expiry; full accounts never do."""
    info = _load_json(ACCOUNTS, {}).get(account_id, {})
    expires = int(info.get('expires', 0) or 0)
    return bool(expires) and time.time() > expires


def set_account_tier(account_id, tier='full', days=0):
    accounts = _load_json(ACCOUNTS, {})
    entry = accounts.get(account_id)
    if entry is None:
        return False
    entry['tier'] = tier
    if days and days > 0:
        entry['expires'] = int(time.time()) + days * 86400
    else:
        entry.pop('expires', None)      #永久
    accounts[account_id] = entry
    _save_json(ACCOUNTS, accounts)
    return True
