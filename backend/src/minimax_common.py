"""MiniMax constants and voice query independent of the LiveKit SDK."""
from aiohttp import ClientError, ClientSession, ClientTimeout

BASES = {'cn': 'https://api.minimaxi.com', 'global': 'https://api.minimax.io'}
MODELS = {'speech-2.8-turbo', 'speech-2.8-hd', 'speech-2.6-turbo', 'speech-2.6-hd', 'speech-02-turbo'}
DEFAULT_VOICE = 'Chinese (Mandarin)_Lyrical_Voice'


class ProviderError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def error_code(status):
    return {1004: 'minimax_key_rejected', 1002: 'minimax_rate_limit', 1039: 'minimax_rate_limit',
            1008: 'minimax_balance', 2013: 'minimax_parameters_invalid'}.get(status, 'minimax_unavailable')


def normalize_voices(payload):
    voices, seen = [], set()
    for field, kind in [('voice_cloning', 'cloned'), ('voice_generation', 'generated'), ('system_voice', 'system')]:
        entries = payload.get(field) or []
        if not isinstance(entries, list):
            continue
        for entry in entries[:2000]:
            if not isinstance(entry, dict):
                continue
            voice_id = entry.get('voice_id')
            if not isinstance(voice_id, str) or not 1 <= len(voice_id) <= 200 or voice_id in seen:
                continue
            seen.add(voice_id)
            name = entry.get('voice_name')
            description = entry.get('description') or []
            if isinstance(description, list):
                description = ' '.join(x for x in description if isinstance(x, str))
            voices.append({'id': voice_id, 'name': name[:120] if isinstance(name, str) and name else voice_id,
                           'kind': kind, 'description': description[:300] if isinstance(description, str) else ''})
    return voices


async def query_voices(api_key, region='cn'):
    if region not in BASES:
        raise ProviderError('minimax_parameters_invalid')
    try:
        async with ClientSession(timeout=ClientTimeout(total=15, connect=8)) as client:
            async with client.post(BASES[region] + '/v1/get_voice', json={'voice_type': 'all'},
                                   headers={'Authorization': f'Bearer {api_key}'}) as response:
                if response.status != 200:
                    raise ProviderError({401: 'minimax_key_rejected', 403: 'minimax_key_rejected',
                                         402: 'minimax_balance', 429: 'minimax_rate_limit'}.get(response.status, 'minimax_unavailable'))
                raw = await response.content.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ProviderError('minimax_invalid_response')
                import json
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError()
                if (payload.get('base_resp') or {}).get('status_code') != 0:
                    raise ProviderError(error_code((payload.get('base_resp') or {}).get('status_code')))
                return normalize_voices(payload)
    except (ClientError, TimeoutError):
        raise ProviderError('minimax_unavailable') from None
    except (ValueError, TypeError, AttributeError):
        raise ProviderError('minimax_invalid_response') from None
