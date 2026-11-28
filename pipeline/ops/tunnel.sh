#!/bin/bash
# Keep an SSH tunnel laptop:8765 -> <box>:8765 (Ditto renderer) up, reconnecting forever.
# The media server (server/app.py) reconnects to it on its own, so a dropped tunnel only costs a few seconds
# of voice-only turns.
#
#   pipeline/ops/tunnel.sh nc-9-3-3
BOX=${1:-nc-9-3-3}
PORT=${2:-8765}
while true; do
  echo "[tunnel] $(date +%T) connecting localhost:$PORT -> $BOX:$PORT"
  ssh -N -o BatchMode=yes -o LogLevel=ERROR -o ExitOnForwardFailure=yes \
      -o ServerAliveInterval=10 -o ServerAliveCountMax=3 \
      -L "$PORT:127.0.0.1:$PORT" "$BOX"
  echo "[tunnel] $(date +%T) dropped (exit $?), retrying in 3s"
  sleep 3
done
