"""Client side of render/ditto_server.py, kept connected through the SSH tunnel.

If the renderer is down, `available` is False and turns go out voice-only (browser shows the
static emotion image). Audio is never blocked on this link.
"""
from __future__ import annotations

import asyncio
import json
import logging
import struct
from typing import Awaitable, Callable

import numpy as np
import soxr

log = logging.getLogger("ditto")
HEADER = struct.Struct("<IId")


class DittoLink:
    def __init__(self, url: str):
        self.url = url
        self.ws = None
        self.on_frame: Callable[[int, int, bytes], Awaitable[None]] | None = None
        self.on_event: Callable[[dict], Awaitable[None]] | None = None
        self.on_status: Callable[[bool], Awaitable[None]] | None = None
        self._rs: soxr.ResampleStream | None = None
        self._task: asyncio.Task | None = None

    @property
    def available(self) -> bool:
        return self.ws is not None

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def _run(self):
        import websockets
        while True:
            try:
                async with websockets.connect(self.url, max_size=2**24, compression=None,
                                              ping_interval=10, ping_timeout=10, open_timeout=5) as ws:
                    self.ws = ws
                    log.info("connected %s", self.url.split("?")[0])
                    await self._status(True)
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            utt, idx, _ = HEADER.unpack_from(msg)
                            if self.on_frame:
                                await self.on_frame(utt, idx, msg[HEADER.size:])
                        elif self.on_event:
                            await self.on_event(json.loads(msg))
            except Exception as e:  # noqa: BLE001 - keep reconnecting whatever happens
                log.warning("renderer link down: %s", e)
            if self.ws is not None:
                self.ws = None
                await self._status(False)
            await asyncio.sleep(2)

    async def _status(self, up: bool):
        if self.on_status:
            await self.on_status(up)

    async def _send(self, payload):
        if self.ws is None:
            return False
        try:
            await self.ws.send(payload)
            return True
        except Exception:  # noqa: BLE001
            return False

    async def begin(self, utt: int, face: str, emo) -> bool:
        self._rs = soxr.ResampleStream(24000, 16000, 1, dtype="float32")
        return await self._send(json.dumps({"type": "start", "utt": utt, "face": face, "emo": list(emo)}))

    async def feed(self, pcm24k: np.ndarray):
        if self._rs is None:
            return
        pcm16 = self._rs.resample_chunk(pcm24k)
        if len(pcm16):
            await self._send(pcm16.astype("<f4").tobytes())

    async def end(self):
        if self._rs is not None:
            tail = self._rs.resample_chunk(np.zeros(0, np.float32), last=True)
            if len(tail):
                await self._send(tail.astype("<f4").tobytes())
            self._rs = None
        await self._send(json.dumps({"type": "end"}))

    async def interrupt(self):
        self._rs = None
        await self._send(json.dumps({"type": "interrupt"}))
