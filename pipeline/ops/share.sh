#!/bin/bash
# Share the patient media server with the team: starts it with an access token and opens a
# Cloudflare quick tunnel (no Cloudflare account needed). Prints the URL to hand out.
#
#   pipeline/ops/share.sh            # Ctrl+C stops both
#
# Needs: cloudflared on PATH, pipeline/.venv, MISTRAL_API_KEY in the repo-root .env.
# Live video additionally needs the renderer tunnel (ops/tunnel.sh) on this machine; without it the
# shared patient still talks, with a still image.
#
# The token is kept in pipeline/.media_token (git-ignored) so the link stays valid across restarts;
# delete that file to revoke it. The trycloudflare.com hostname changes on every start.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=${PORT:-8100}
[ -s .media_token ] || python3 -c "import secrets; print(secrets.token_urlsafe(18))" > .media_token
export MEDIA_TOKEN=$(cat .media_token)
LOG=$(mktemp -t cloudflared.XXXX)

cleanup() { kill "$UV_PID" "$CF_PID" 2>/dev/null || true; rm -f "$LOG"; }
trap cleanup EXIT INT TERM

.venv/bin/uvicorn server.app:app --host 127.0.0.1 --port "$PORT" --log-level warning &
UV_PID=$!
cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" > "$LOG" 2>&1 &
CF_PID=$!

for _ in $(seq 60); do
  URL=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOG" | head -1 || true)
  [ -n "$URL" ] && break
  sleep 1
done
if [ -z "${URL:-}" ]; then echo "cloudflared did not come up:"; cat "$LOG"; exit 1; fi

cat <<EOF

  Patient media server is shared.

  Demo page   : $URL/?token=$MEDIA_TOKEN
  Base URL    : $URL
  Token       : $MEDIA_TOKEN

  For frontend/ dev: put these in frontend/.env.local
    MEDIA_URL=$URL
    VITE_MEDIA_TOKEN=$MEDIA_TOKEN
  (see pipeline/README.md, "Use it from the app")

  Only one person gets live video at a time (single renderer). Ctrl+C to stop.
EOF
wait "$CF_PID"
