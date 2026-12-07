"""Small pre-publication sanity scanner; not a replacement for a full secret scanner."""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    'API key': re.compile(r'\bsk-[A-Za-z0-9_-]{20,}'),
    'GitHub token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})'),
    'JWT': re.compile(r'\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}'),
    'private key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'local machine path': re.compile(r'/Users/[A-Za-z0-9_.-]+/'),
    'deployment app id': re.compile(r'\bapp_[a-z0-9]{9,}\b'),
}
# These are explicitly invalid test strings, not live credentials.
ALLOWED_TEST_KEYS = {'sk-placeholder-input-test-not-a-real-key','sk-placeholder-no-network-call'}
SKIP = {'.git','node_modules','.venv','dist','__pycache__','.cache'}
errors=[]
for path in ROOT.rglob('*'):
    if not path.is_file() or any(part in SKIP for part in path.relative_to(ROOT).parts): continue
    if path.name.endswith('.private.json') or path.suffix in {'.exe','.dll'}:
        errors.append(f'{path.relative_to(ROOT)}: private configuration or local executable');continue
    if path.name.startswith('.env') or path.suffix in {'.bin','.onnx','.pem','.key','.zip','.wav','.mp3','.aiff'}:
        errors.append(f'{path.relative_to(ROOT)}: forbidden artifact');continue
    if path.stat().st_size > 2_000_000: errors.append(f'{path.relative_to(ROOT)}: unexpectedly large file')
    text=path.read_text(encoding='utf-8',errors='replace')
    for label,pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            if label=='API key' and match.group() in ALLOWED_TEST_KEYS: continue
            errors.append(f'{path.relative_to(ROOT)}: {label} pattern')
    for host in ['bytedpypi.'+'byted.org','bnpm.'+'byted.org','bytedance.'+'doubao.link']:
        if host in text and path.name!='check_publication.py': errors.append(f'{path.relative_to(ROOT)}: private registry/deployment host')
if errors:
    print('\n'.join(errors));sys.exit(1)
print('PASS: publication source sanity scan (no raw secrets printed).')
