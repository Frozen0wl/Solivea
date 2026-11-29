#!/bin/bash
# Restart the Ditto renderer on the GPU box (lives in /var/tmp, never NFS home).
cd /var/tmp/toyi_solivea
mkdir -p faces
# link repo patients; patients added through the API live in real folders here and are left alone
for d in pipeline/assets/faces/*/; do
  n=$(basename "$d")
  if [ -d "faces/$n" ] && [ ! -L "faces/$n" ]; then continue; fi
  ln -sfn "$PWD/$d" "faces/$n"
done
for p in $(pgrep -u "$USER" -f "pipeline/render/ditto_server"); do [ "$p" != "$$" ] && kill "$p"; done
sleep 2
# once a token exists (render/serve_public.sh), the renderer never runs without it: a public tunnel may point here
[ -s .ditto_token ] && export DITTO_TOKEN=$(cat .ditto_token)
# face restoration strength (GFPGAN): env DITTO_RESTORE, else .ditto_restore, else off
[ -z "${DITTO_RESTORE:-}" ] && [ -s .ditto_restore ] && export DITTO_RESTORE=$(cat .ditto_restore)
[ -z "${DITTO_STEPS:-}" ] && [ -s .ditto_steps ] && export DITTO_STEPS=$(cat .ditto_steps)
# DITTO_HOST=0.0.0.0 serves on all interfaces (a forwarded port on a rented box, no tunnel); only with a token
HOST=127.0.0.1
if [ -n "${DITTO_HOST:-}" ]; then [ -s .ditto_token ] || { echo "DITTO_HOST needs .ditto_token"; exit 1; }; HOST=$DITTO_HOST; fi
nohup nice -n 5 venv/bin/python pipeline/render/ditto_server.py --host "$HOST" --port "${1:-8765}" > ditto_server.log 2>&1 < /dev/null &
for i in $(seq 120); do grep -q -E "serving|Traceback" ditto_server.log && break; sleep 1; done
grep -E "ditto\]|Error" ditto_server.log
