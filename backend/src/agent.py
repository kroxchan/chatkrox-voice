"""DeepSeek model factory used by the local LiveKit bridge.
The original Agent starter remains credited in README and licenses/.
No LiveKit Inference or Cloud registration is required by this adapter.
"""
import os
from livekit.plugins import openai


def build_llm(api_key=None):
    api_key = (api_key or os.environ.get('DEEPSEEK_API_KEY', '')).strip()
    if not api_key:
        raise RuntimeError('DeepSeek API Key is required')
    return openai.LLM(
        model=os.environ.get('DEEPSEEK_MODEL', 'deepseek-flash'),
        base_url='https://api.deepseek.com', api_key=api_key,
        extra_body={'thinking': {'type': 'disabled'}},
        prompt_cache_breakpoints=False,
    )
