"""Client side of render/ditto_server.py (SSH tunnel or the box's public wss:// endpoint).

If the renderer is down, `available` is False and turns go out voice-only (browser shows the
static emotion image). Audio is never blocked on this link.

Fallback renderers: DittoLink(primary, fallbacks=[...]) tries the primary first and the fallbacks in
order. While on a fallback it checks the primary every PRIMARY_RECHECK_S and switches back when it
answers again, but only between utterances (never mid-sentence).
"Not working" includes too slow: if the primary renders below SLOW_FPS in SLOW_STRIKES utterances in a
row (playback needs 25 fps, a busy GPU gave ~15), it is avoided for SLOW_AVOID_S and the fallback is used.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import logging
import struct
import time
from typing import Awaitable, Callable

import numpy as np
import soxr

log = logging.getLogger("ditto")
HEADER = struct.Struct("<IId")
PRIMARY_RECHECK_S = 30
SLOW_FPS = 20          # below this the video visibly lags (frames arrive later and later)
SLOW_MIN_FRAMES = 50   # judge an utterance once it has this many frames (~2 s)
SLOW_STRIKES = 2       # this many slow utterances in a row on the primary -> use the fallback
SLOW_AVOID_S = 300     # then try the primary again after this long (and measure again)


def _safe(url: str) -> str:
    return url.split("?")[0]  # never log or show the renderer token


class DittoLink:
    def __init__(self, url: str, fallbacks: list[str] | None = None):
        self.urls = [url] + [u for u in (fallbacks or []) if u and u != url]
        self.url = url  # the renderer currently in use (or being tried)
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
        self._frame_t: list[float] = []      # arrival times of the current utterance's frames
        self._judged = False                 # current utterance already measured
        self._strikes = 0                    # consecutive slow utterances on the primary
        self._avoid_primary_until = 0.0
        self._next = None                    # (index, open connection) waiting to take over

    @property
    def available(self) -> bool:
        return self.ws is not None

    @property
    def active(self) -> str:
        """Token-free address of the renderer in use, and whether it is the primary."""
        return _safe(self.url) + ("" if self.url == self.urls[0] else " (fallback)")

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def _open(self, url: str):
        import websockets
        return await websockets.connect(url, max_size=2**24, compression=None,
                                        ping_interval=10, ping_timeout=10, open_timeout=5)

    async def _handover(self, ws, index: int, conn):
        """Make-before-break: `conn` (already open) replaces `ws` once no utterance is streaming,
        so a reply never starts while no renderer is connected."""
        while self._rs is not None:  # let the current utterance finish
            await asyncio.sleep(0.5)
        self._next = (index, conn)
        await ws.close()

    async def _primary_back(self, ws):
        """On a fallback: switch back as soon as the primary answers again (between utterances)."""
        while True:
            await asyncio.sleep(PRIMARY_RECHECK_S)
            if time.monotonic() < self._avoid_primary_until:
                continue  # primary was too slow: give it SLOW_AVOID_S before trying again
            try:
                conn = await self._open(self.urls[0])
            except Exception:  # noqa: BLE001 - primary still down
                continue
            log.info("primary renderer %s is back, switching from %s", _safe(self.urls[0]), _safe(self.url))
            await self._handover(ws, 0, conn)
            return

    async def _run(self):
        i = 0  # index into self.urls: start with the primary
        while True:
            pre, self._next = self._next, None  # connection opened ahead by a handover
            conn = None
            if pre:
                i, conn = pre
            elif i == 0 and len(self.urls) > 1 and time.monotonic() < self._avoid_primary_until:
                i = 1  # primary was too slow a moment ago
            self.url = self.urls[i]
            back = None
            try:
                conn = conn or await self._open(self.url)
                async with conn as ws:
                    self.ws = ws
                    log.info("connected %s%s", _safe(self.url), "" if i == 0 else " (fallback)")
                    await self._status(True)
                    if self.on_connect:
                        asyncio.create_task(self.on_connect())
                    if i > 0:
                        back = asyncio.create_task(self._primary_back(ws))
                    i = 0  # after this connection ends, try the primary first again
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            utt, idx, _ = HEADER.unpack_from(msg)
                            self._measure(ws)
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
                log.warning("renderer link down (%s): %s", _safe(self.url), e)
                if self.ws is None and len(self.urls) > 1:
                    i = (i + 1) % len(self.urls)  # couldn't connect: try the next renderer right away
            if back:
                back.cancel()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("renderer link down"))
            self._pending.clear()
            if self.ws is not None:
                self.ws = None
                if not self._next:  # a handover reconnects at once: don't flash "no video"
                    await self._status(False)
            if not self._next:
                await asyncio.sleep(2 if i == 0 else 0.5)

    def _measure(self, ws):
        """Frame rate of the current utterance on the primary; too slow twice -> fallback."""
        if self._judged or len(self.urls) < 2 or self.url != self.urls[0]:
            return
        self._frame_t.append(time.monotonic())
        if len(self._frame_t) < SLOW_MIN_FRAMES:
            return
        self._judged = True
        fps = (len(self._frame_t) - 1) / max(1e-6, self._frame_t[-1] - self._frame_t[0])
        if fps >= SLOW_FPS:
            self._strikes = 0
            return
        self._strikes += 1
        log.warning("primary renderer slow: %.1f fps (strike %d/%d)", fps, self._strikes, SLOW_STRIKES)
        if self._strikes >= SLOW_STRIKES:
            self._strikes = 0
            self._avoid_primary_until = time.monotonic() + SLOW_AVOID_S
            asyncio.create_task(self._switch_when_idle(ws))

    async def _switch_when_idle(self, ws):
        """Primary too slow: connect a fallback first, then hand over between utterances."""
        for j in range(1, len(self.urls)):
            try:
                conn = await self._open(self.urls[j])
            except Exception as e:  # noqa: BLE001 - try the next fallback
                log.warning("fallback renderer %s unreachable: %s", _safe(self.urls[j]), e)
                continue
            log.warning("switching to fallback renderer %s for %d s", _safe(self.urls[j]), SLOW_AVOID_S)
            await self._handover(ws, j, conn)
            return
        self._avoid_primary_until = 0  # no fallback reachable: a slow renderer beats none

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
        self._frame_t, self._judged = [], False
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
