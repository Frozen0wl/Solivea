"""Mac-side Whisper worker for the hosted site (see remote_stt.py).

Connects out to the server and transcribes the recordings it sends with the local Whisper
(stt.py: large-v3-turbo on the Apple GPU, with the silence/hallucination guards).
Reconnects on its own when the network drops or the server restarts.

Run from backend/:   uv run python stt_worker.py
Settings (repo-root .env): STT_WORKER_TOKEN (required, same value as on the server),
                           STT_WORKER_URL (default wss://solivea.melihy.net/api/stt-worker)
"""

import asyncio
import base64
import json
import os
import time
from pathlib import Path

import websockets
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

import stt  # noqa: E402  (after .env, so WHISPER_* settings apply)

URL = os.environ.get("STT_WORKER_URL", "wss://solivea.melihy.net/api/stt-worker")
TOKEN = os.environ["STT_WORKER_TOKEN"]


async def serve(ws) -> None:
    async for raw in ws:
        m = json.loads(raw)
        try:
            text, ms = await asyncio.to_thread(stt.transcribe, base64.b64decode(m["audio"]))
            await ws.send(json.dumps({"id": m["id"], "text": text, "ms": ms}))
            print(f"{time.strftime('%H:%M:%S')} {ms:4d} ms  {text!r}", flush=True)
        except Exception as ex:  # noqa: BLE001
            await ws.send(json.dumps({"id": m["id"], "error": str(ex)[:200]}))


async def main() -> None:
    print(f"Loading Whisper ({stt.ENGINE}, {stt.MODEL})...", flush=True)
    await asyncio.to_thread(stt.warm_up)
    delay = 1
    while True:
        try:
            async with websockets.connect(
                URL, additional_headers={"Authorization": f"Bearer {TOKEN}"},
                max_size=16 * 1024 * 1024, ping_interval=15, ping_timeout=10,
            ) as ws:
                print(f"Connected to {URL}", flush=True)
                delay = 1
                await serve(ws)
        except Exception as ex:  # noqa: BLE001
            print(f"Disconnected ({ex!r}), retrying in {delay}s", flush=True)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


if __name__ == "__main__":
    asyncio.run(main())
