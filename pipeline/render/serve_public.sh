#!/bin/bash
# Expose ONLY the Ditto renderer from the GPU box through a Cloudflare quick tunnel, behind a token.
# Teammates get a wss:// URL + token for their media server's DITTO_URL. No SSH access is shared,
# and no API keys live on the box (TTS runs on each teammate's laptop with their own key).
#
#   ssh nc-9-3-3 'bash /var/tmp/toyi_solivea/pipeline/render/serve_public.sh'        # start / restart
#   ssh nc-9-3-3 'bash /var/tmp/toyi_solivea/pipeline/render/serve_public.sh stop'   # take it offline
#
# Uses HTTP/2 to Cloudflare (TUM blocks the default QUIC/UDP).
# Token: $R/.ditto_token (mode 600; /var/tmp is shared scratch). Delete it and rerun to rotate.
# The trycloudflare hostname changes on every (re)start; the current one is kept in $R/public_url.
set -euo pipefail
R=/var/tmp/toyi_solivea
CF_VERSION=2026.11.2
cd "$R"
umask 077

stop_cf() { for p in $(pgrep -u "$USER" -f "[c]loudflared tunnel --no-autoupdate"); do kill "$p"; done; }

if [ "${1:-}" = "stop" ]; then
  stop_cf
  rm -f public_url
  echo "public tunnel stopped (renderer itself still runs locally; restart_ditto.sh to restart it)"
  exit 0
fi

if [ ! -x bin/cloudflared ]; then
  mkdir -p bin
  curl -sL -o bin/cloudflared "https://github.com/cloudflare/cloudflared/releases/download/$CF_VERSION/cloudflared-linux-amd64"
  chmod 700 bin/cloudflared
fi
[ -s .ditto_token ] || python3 -c "import secrets; print(secrets.token_urlsafe(24))" > .ditto_token
chmod 600 .ditto_token

# renderer with the token (restart_ditto.sh picks up .ditto_token itself)
bash pipeline/render/restart_ditto.sh

stop_cf
sleep 1
nohup nice -n 5 bin/cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8765 > cloudflared.log 2>&1 < /dev/null &
for _ in $(seq 60); do
  URL=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' cloudflared.log | head -1 || true)
  [ -n "$URL" ] && break
  sleep 1
done
if [ -z "${URL:-}" ]; then echo "cloudflared did not come up:"; tail -20 cloudflared.log; exit 1; fi
WSS=${URL/https:/wss:}
echo "$WSS" > public_url

cat <<EOF

  Ditto renderer is public (token-protected).

  For a teammate's media server, in the repo-root .env:
    DITTO_URL=$WSS/?token=$(cat .ditto_token)

  Stop:  bash $R/pipeline/render/serve_public.sh stop
EOF
