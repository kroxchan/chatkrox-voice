#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
mode="${1:-${VOICE_TRANSPORT:-livekit}}"
case "$mode" in livekit|ws|both) ;; *) printf 'Usage: bash start.command [livekit|ws|both]\n'; exit 1 ;; esac
export VOICE_TRANSPORT="$mode"
test -x .venv/bin/python || { printf 'Run uv sync --frozen in backend/ first.\n'; exit 1; }
test -r whisper-base/model.bin || { printf 'Run .venv/bin/python src/download_model.py first.\n'; exit 1; }
export WHISPER_MODEL="$PWD/whisper-base"
export VOICE_ALLOWED_ORIGIN="${VOICE_ALLOWED_ORIGIN:-http://127.0.0.1:5173}"
# WS-only: no LiveKit binary check, no RTC ports, no Silero or AgentSession.
if [[ "$mode" == ws ]]; then
  exec .venv/bin/python src/local_miaoda_bridge.py --mode ws
fi
if [[ "$(uname -s)" != "Darwin" ]]; then
  printf 'LiveKit loopback launcher requires macOS; use WS-only or your own RTC server.\n'; exit 1
fi
server="${LIVEKIT_SERVER_BIN:-$(command -v livekit-server || true)}"
if [[ -z "$server" || ! -x "$server" ]]; then
  printf 'Install livekit-server or set LIVEKIT_SERVER_BIN.\n'; exit 1
fi
for port in 7880 "${VOICE_PORT:-18787}"; do
  if /usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null; then
    printf 'Port %s is occupied; no existing process was stopped.\n' "$port"; exit 1
  fi
done
export LOCAL_LIVEKIT_KEY=local-trial
export LOCAL_LIVEKIT_SECRET="$(/usr/bin/openssl rand -hex 32)"
LIVEKIT_KEYS="$LOCAL_LIVEKIT_KEY: $LOCAL_LIVEKIT_SECRET" "$server" --bind 127.0.0.1 --node-ip 127.0.0.1 --udp-port 7882 --config-body $'rtc:\n  tcp_port: 0\n  use_external_ip: false\n  enable_loopback_candidate: true\n  interfaces:\n    includes: [lo0]\nlogging:\n  level: error' &
server_pid=$!
trap 'kill -TERM "$server_pid" 2>/dev/null || true; wait "$server_pid" 2>/dev/null || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for _ in 1 2 3 4 5; do
  kill -0 "$server_pid"
  /usr/bin/curl -fsS --max-time 2 http://127.0.0.1:7880/ >/dev/null 2>&1 && break
  sleep 1
done
/usr/bin/curl -fsS --max-time 2 http://127.0.0.1:7880/ >/dev/null
.venv/bin/python src/local_miaoda_bridge.py --mode "$mode"
