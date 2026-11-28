"""Client side of render/ditto_server.py (SSH tunnel or the box's public wss:// endpoint).

If the renderer is down, `available` is False and turns go out voice-only (browser shows the
static emotion image). Audio is never blocked on this link.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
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
        self._pending: dict[str, asyncio.Future] = {}
        self.current_utt: int | None = None  # utterance that owns the renderer stream from this server
        self._req = itertools.count(1)
        self.on_connect: Callable[[], Awaitable[None]] | None = None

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
                    if self.on_connect:
                        asyncio.create_task(self.on_connect())
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            utt, idx, _ = HEADER.unpack_from(msg)
                            if self.on_frame:
                                await self.on_frame(utt, idx, msg[HEADER.size:])
                        else:
                            m = json.loads(msg)
                            fut = self._pending.pop(str(m.get("req")), None) if m.get("req") else None
                            if fut and not fut.done():
                                fut.set_result(m)
                            elif self.on_event:
                                await self.on_event(m)
            except Exception as e:  # noqa: BLE001 - keep reconnecting whatever happens
                log.warning("renderer link down: %s", e)
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("renderer link down"))
            self._pending.clear()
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

    async def request(self, msg: dict, timeout: float = 60) -> dict:
        """Send a request to the renderer and wait for its reply (matched by "req")."""
        if self.ws is None:
            raise ConnectionError("renderer not connected")
        rid = f"r{next(self._req)}"
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        if not await self._send(json.dumps({**msg, "req": rid})):
            self._pending.pop(rid, None)
            raise ConnectionError("renderer send failed")
        try:
            reply = await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)
        if reply.get("type") == "error":
            raise ValueError(reply.get("msg", "renderer error"))
        return reply

    # -- characters on the shared renderer --
    async def faces(self) -> dict:
        return await self.request({"type": "faces"})

    async def put_face(self, face: str, png: bytes) -> dict:
        return await self.request({"type": "put_face", "face": face, "png_b64": base64.b64encode(png).decode()}, 120)

    async def put_meta(self, patient: str, meta: dict) -> dict:
        return await self.request({"type": "put_meta", "patient": patient, "meta": meta})

    async def get_face(self, face: str) -> bytes:
        return base64.b64decode((await self.request({"type": "get_face", "face": face}))["png_b64"])

    # -- utterances --
    async def begin(self, utt: int, face: str, emo, pose: list[dict] | None = None,
                    expr_from: str | None = None) -> bool:
        self.current_utt = utt
        self._rs = soxr.ResampleStream(24000, 16000, 1, dtype="float32")
        msg = {"type": "start", "utt": utt, "face": face, "emo": list(emo)}
        if pose:
            msg["pose"] = pose
        if expr_from:
            msg["expr_from"] = expr_from  # renderer morphs from that emotion's expression
        return await self._send(json.dumps(msg))

    async def expr(self, face: str, utt: int | None = None):
        """Morph to another emotion's expression mid-utterance."""
        if utt is not None and utt != self.current_utt:
            return
        await self._send(json.dumps({"type": "expr", "face": face}))

    async def pose(self, target: dict):
        """Live head/gaze target for the current utterance (frames not yet rendered)."""
        await self._send(json.dumps({"type": "pose", **target}))

    async def feed(self, pcm24k: np.ndarray, utt: int | None = None):
        # several sessions share this link: audio of a superseded utterance must not reach the renderer
        if self._rs is None or (utt is not None and utt != self.current_utt):
            return
        pcm16 = self._rs.resample_chunk(pcm24k)
        if len(pcm16):
            await self._send(pcm16.astype("<f4").tobytes())

    async def end(self, utt: int | None = None):
        if utt is not None and utt != self.current_utt:
            return
        if self._rs is not None:
            tail = self._rs.resample_chunk(np.zeros(0, np.float32), last=True)
            if len(tail):
                await self._send(tail.astype("<f4").tobytes())
            self._rs = None
        await self._send(json.dumps({"type": "end"}))

    async def interrupt(self, utt: int | None = None):
        if utt is not None and utt != self.current_utt:
            return  # someone else's utterance is live now; leave it alone
        self._rs = None
        await self._send(json.dumps({"type": "interrupt"}))
