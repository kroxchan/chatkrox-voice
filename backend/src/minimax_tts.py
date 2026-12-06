"""MiniMax HTTP streaming adapter for the existing LiveKit Agents session.
Protocol source: https://platform.minimaxi.com/docs/api-reference/speech-t2a-http.md
No credentials persisted; no raw provider payloads logged. No silent voice fallback.
"""
import json
from aiohttp import ClientError, ClientSession, ClientTimeout
from livekit.agents import APIConnectOptions, APIStatusError, tts, utils

BASES = {'cn': 'https://api.minimaxi.com', 'global': 'https://api.minimax.io'}
MODELS = {'speech-2.8-turbo', 'speech-2.8-hd', 'speech-2.6-turbo', 'speech-2.6-hd', 'speech-02-turbo'}
DEFAULT_VOICE = 'Chinese (Mandarin)_Lyrical_Voice'


def error_code(status):
    return {1004:'minimax_key_rejected', 1002:'minimax_rate_limit', 1039:'minimax_rate_limit',
            1008:'minimax_balance', 2013:'minimax_parameters_invalid'}.get(status,'minimax_unavailable')


def packet_audio(packet):
    code = (packet.get('base_resp') or {}).get('status_code',0)
    if code != 0:
        raise APIStatusError(error_code(code), status_code=code, retryable=False)
    data = packet.get('data') or {}
    audio = data.get('audio')
    if not audio: return b''
    try: return bytes.fromhex(audio)
    except (ValueError,TypeError):
        raise APIStatusError('minimax_invalid_audio', retryable=False) from None


def normalize_voices(payload):
    voices, seen = [], set()
    for field, kind in [('voice_cloning','cloned'),('voice_generation','generated'),('system_voice','system')]:
        entries = payload.get(field) or []
        if not isinstance(entries,list): continue
        for entry in entries:
            if not isinstance(entry,dict): continue
            voice_id = entry.get('voice_id')
            if not isinstance(voice_id,str) or not 1 <= len(voice_id) <= 200 or voice_id in seen: continue
            seen.add(voice_id)
            name = entry.get('voice_name')
            description = entry.get('description') or []
            if isinstance(description,list): description = ' '.join(x for x in description if isinstance(x,str))
            voices.append({'id':voice_id,'name':name[:120] if isinstance(name,str) and name else voice_id,
                           'kind':kind,'description':description[:300] if isinstance(description,str) else ''})
    return voices


async def query_voices(api_key, region='cn'):
    if region not in BASES: raise APIStatusError('minimax_parameters_invalid',retryable=False)
    try:
        async with ClientSession(timeout=ClientTimeout(total=15,connect=8)) as client:
            async with client.post(BASES[region]+'/v1/get_voice', json={'voice_type':'all'},
                                   headers={'Authorization':f'Bearer {api_key}'}) as response:
                if response.status != 200:
                    code={401:'minimax_key_rejected',403:'minimax_key_rejected',402:'minimax_balance',
                          429:'minimax_rate_limit'}.get(response.status,'minimax_unavailable')
                    raise APIStatusError(code,status_code=response.status,retryable=False)
                payload=await response.json()
                if not isinstance(payload,dict): raise ValueError('invalid response')
                base=payload.get('base_resp') or {}
                if base.get('status_code') != 0:
                    raise APIStatusError(error_code(base.get('status_code')),retryable=False)
                return normalize_voices(payload)
    except (ClientError,TimeoutError):
        raise APIStatusError('minimax_unavailable',retryable=False) from None
    except (ValueError,TypeError):
        raise APIStatusError('minimax_invalid_response',retryable=False) from None


class MiniMaxTTS(tts.TTS):
    def __init__(self, *, api_key, region='cn', model='speech-2.8-turbo', voice=DEFAULT_VOICE):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False),sample_rate=24000,num_channels=1)
        if region not in BASES or model not in MODELS: raise ValueError('minimax_parameters_invalid')
        self._key, self._base, self._model, self._voice = api_key, BASES[region], model, voice

    @property
    def model(self): return self._model

    @property
    def provider(self): return 'MiniMax'

    def synthesize(self,text,*,conn_options=APIConnectOptions(max_retry=0,timeout=20)):
        return MiniMaxSpeech(tts=self,input_text=text,conn_options=conn_options)


class MiniMaxSpeech(tts.ChunkedStream):
    async def _run(self, output_emitter):
        owner=self._tts
        body={'model':owner._model,'text':self.input_text,'stream':True,
              'stream_options':{'exclude_aggregated_audio':True},
              'voice_setting':{'voice_id':owner._voice,'speed':1,'vol':1,'pitch':0},
              'audio_setting':{'sample_rate':24000,'format':'mp3','bitrate':128000,'channel':1},
              'language_boost':'Chinese'}
        output_emitter.initialize(request_id=utils.shortuuid(),sample_rate=24000,num_channels=1,
                                  mime_type='audio/mpeg',frame_size_ms=20)
        got_audio=False
        def consume(packet):
            nonlocal got_audio
            raw=packet_audio(packet)
            if raw:
                got_audio=True
                output_emitter.push(raw)
        try:
            async with ClientSession(timeout=ClientTimeout(total=90,connect=10,sock_read=20)) as client:
                async with client.post(owner._base+'/v1/t2a_v2',json=body,
                                       headers={'Authorization':f'Bearer {owner._key}'}) as response:
                    if response.status != 200:
                        code={401:'minimax_key_rejected',403:'minimax_key_rejected',
                              402:'minimax_balance',429:'minimax_rate_limit'}.get(response.status,'minimax_unavailable')
                        raise APIStatusError(code,status_code=response.status,retryable=False)
                    if 'text/event-stream' not in response.headers.get('Content-Type',''):
                        consume(await response.json())
                    else:
                        event=[]
                        async for line in response.content:
                            text=line.decode('utf-8').strip()
                            if not text:
                                if event:
                                    payload='\n'.join(event); event=[]
                                    if payload!='[DONE]': consume(json.loads(payload))
                                continue
                            if text.startswith('data:'): event.append(text[5:].strip())
                        if event:
                            payload='\n'.join(event)
                            if payload!='[DONE]': consume(json.loads(payload))
        except (ClientError,TimeoutError):
            raise APIStatusError('minimax_unavailable',retryable=False) from None
        except (ValueError,UnicodeDecodeError):
            raise APIStatusError('minimax_invalid_response',retryable=False) from None
        if not got_audio: raise APIStatusError('minimax_no_audio',retryable=False)
