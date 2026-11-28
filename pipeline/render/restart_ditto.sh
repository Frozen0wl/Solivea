#!/bin/bash
# Restart the Ditto renderer on the GPU box (lives in /var/tmp, never NFS home).
cd /var/tmp/toyi_solivea
mkdir -p faces
for d in pipeline/assets/faces/*/; do ln -sfn "$PWD/$d" "faces/$(basename "$d")"; done
for p in $(pgrep -u "$USER" -f "pipeline/render/ditto_server"); do [ "$p" != "$$" ] && kill "$p"; done
sleep 2
# once a token exists (render/serve_public.sh), the renderer never runs without it: a public tunnel may point here
[ -s .ditto_token ] && export DITTO_TOKEN=$(cat .ditto_token)
nohup nice -n 5 venv/bin/python pipeline/render/ditto_server.py --port "${1:-8765}" > ditto_server.log 2>&1 < /dev/null &
for i in $(seq 120); do grep -q -E "serving|Traceback" ditto_server.log && break; sleep 1; done
grep -E "ditto\]|Error" ditto_server.log
