"""Speech to text on the Mac's GPU for the hosted site.

The Mac runs stt_worker.py, which dials OUT to the server over a WebSocket (/api/stt-worker, bearer
token STT_WORKER_TOKEN) and keeps it open, so it works from any network with no open ports on the Mac.
Each recording is relayed to it and the text comes back (~0.35-0.45 s with large-v3-turbo, against
~0.9 s for base.en on the server CPU).

When no worker is connected, or it doesn't answer within TIMEOUT_S, transcribe() returns None and
the caller falls back to the server's own Whisper (stt.py).
"""

import asyncio
import base64
import itertools
import os
import secrets

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

TOKEN = os.environ.get("STT_WORKER_TOKEN", "")
TIMEOUT_S = float(os.environ.get("STT_WORKER_TIMEOUT", "2"))

router = APIRouter()
_worker: WebSocket | None = None
_pending: dict[int, asyncio.Future] = {}
_ids = itertools.count(1)


def connected() -> bool:
    return _worker is not None


@router.websocket("/api/stt-worker")
async def stt_worker(ws: WebSocket):
    global _worker
    auth = ws.headers.get("authorization", "")
    if not TOKEN or not secrets.compare_digest(auth, f"Bearer {TOKEN}"):  # fail closed without a token
        await ws.close(code=4401)
        return
    await ws.accept()
    old, _worker = _worker, ws  # latest worker wins
    if old is not None:
        try:
            await old.close(code=4000)
        except Exception:
            pass
    print("STT worker connected")
    try:
        while True:
            m = await ws.receive_json()
            fut = _pending.pop(m.get("id"), None)
            if fut and not fut.done():
                fut.set_result(m)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if _worker is ws:
            _worker = None
            print("STT worker disconnected")


async def transcribe(audio: bytes) -> tuple[str, int] | None:
    """(text, worker ms) from the Mac, or None to fall back to local Whisper."""
    global _worker
    ws = _worker
    if ws is None:
        return None
    rid = next(_ids)
    fut = asyncio.get_running_loop().create_future()
    _pending[rid] = fut
    try:
        await ws.send_json({"id": rid, "audio": base64.b64encode(audio).decode()})
        m = await asyncio.wait_for(fut, TIMEOUT_S)
        if "error" in m:
            return None
        return m["text"], m["ms"]
    except Exception as ex:  # timeout, closed socket: use the server's Whisper
        # Drop the worker so the next questions don't wait for the timeout too (a sleeping Mac
        # leaves its socket half-open). A live worker notices the close and reconnects by itself.
        print(f"STT worker failed ({ex!r}), dropping it, using local Whisper")
        if _worker is ws:
            _worker = None
            try:
                await ws.close(code=4008)
            except Exception:
                pass
        return None
    finally:
        _pending.pop(rid, None)
