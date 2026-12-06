"""Download Whisper base into this project; never committed to GitHub."""
from pathlib import Path
from huggingface_hub import snapshot_download

if __name__ == '__main__':
    target = Path(__file__).resolve().parent.parent / 'whisper-base'
    snapshot_download(repo_id='Systran/faster-whisper-base', local_dir=target,
                      allow_patterns=['model.bin','config.json','tokenizer.json','vocabulary.txt'])
    print(f'Model downloaded to {target}')
