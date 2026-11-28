"""Real-time talking-head renderer: Ditto (antgroup/ditto-talkinghead, Apache-2.0) behind a WebSocket.

Runs on a lab GPU box (RTX 5090). Media servers reach it through an SSH tunnel, or through the
box's own Cloudflare tunnel (render/serve_public.sh) with DITTO_TOKEN set: wss://<host>/?token=<token>.

Protocol (several clients may connect; one utterance renders at a time and the latest start wins):
  client -> server
    text {"type": "start", "utt": int, "face": "mark/anxious", "emo": [2, 4]}
    binary  float32 little-endian PCM, 16 kHz mono (any chunk size, faster than real time is fine)
    text {"type": "end"}          flush: render the rest of the audio
    text {"type": "interrupt"}    drop everything for the current utterance
    text {"type": "faces"}        list available face keys
  server -> client
    binary  HEADER (utt u32, frame u32, server_ms f64) + JPEG frame, 25 fps timeline
    text {"type": "started", "utt", "setup_ms"} | {"type": "done", "utt", "frames", "first_frame_ms"}
    text {"type": "faces", "faces": [...]} | {"type": "error", "msg"}
    text {"type": "preempted", "utt"}   another client started; finish this utterance voice-only

Frame i of an utterance belongs at audio time i * 40 ms; the client schedules playback.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

import numpy as np

DITTO = Path(os.environ.get("DITTO_ROOT", "/var/tmp/toyi_solivea/ditto-talkinghead"))
FACES = Path(os.environ.get("FACES_ROOT", "/var/tmp/toyi_solivea/faces"))
sys.path.insert(0, str(DITTO))
os.chdir(DITTO)

import onnxruntime as ort  # noqa: E402

ort.preload_dlls()  # CUDA 12 libs from the torch wheels

import cv2  # noqa: E402
import stream_pipeline_online as spo  # noqa: E402

HEADER = struct.Struct("<IId")
SR = 16000
CHUNK = (3, 5, 2)                       # Ditto online chunking (frames of 40 ms)
SPLIT = int(sum(CHUNK) * 0.04 * SR) + 80  # 6480 samples per hubert window
HOP = CHUNK[1] * 640                     # 3200 samples = 5 frames
ONLINE_KW = dict(online_mode=True, overlap_v2=70, sampling_timesteps=10)


class _NullWriter:
    """setup() builds an mp4 writer; we replace it with a frame callback afterwards."""

    def __init__(self, *a, **k):
        pass

    def __call__(self, *a, **k):
        pass

    def close(self):
        pass


spo.VideoWriterByImageIO = _NullWriter


class FrameSink:
    def __init__(self, on_frame):
        self.on_frame = on_frame

    def __call__(self, img, fmt="rgb"):
        self.on_frame(img)

    def close(self):
        pass


class Renderer:
    def __init__(self, out_size: int, jpeg_q: int):
        t = time.perf_counter()
        self.sdk = spo.StreamSDK("./checkpoints/ditto_cfg/v0.4_hubert_cfg_pytorch.pkl",
                                 "./checkpoints/ditto_pytorch")
        self.out_size, self.jpeg_q = out_size, jpeg_q
        # cache avatar registration per face image: setup() then costs ~ms instead of re-detecting
        reg = self.sdk.avatar_registrar
        cache: dict = {}

        def cached(src, **kw):
            key = (src, tuple(sorted((k, str(v)) for k, v in kw.items())))
            if key not in cache:
                cache[key] = reg(src, **kw)
            return cache[key]

        self.sdk.avatar_registrar = cached
        self.active = False
        print(f"[ditto] loaded in {time.perf_counter() - t:.1f}s", flush=True)

    def faces(self) -> list[str]:
        return sorted(str(p.relative_to(FACES).with_suffix("")) for p in FACES.glob("*/*.png"))

    def warm(self):
        """Register every face once and run a short dummy utterance so CUDA kernels are compiled."""
        faces = self.faces()
        # empty audio is not enough: cuDNN/LMDM paths only get compiled on real-length input
        speechlike = (0.05 * np.random.default_rng(0).standard_normal(SR * 3)).astype(np.float32)
        for i, f in enumerate(faces):
            self.begin(f, [4], lambda *_: None)
            self.feed(speechlike if i < 2 else speechlike[:SR // 2])
            self.end()
        print(f"[ditto] warmed {len(faces)} faces", flush=True)

    # -- utterance lifecycle (called from one worker thread, in order) --
    def begin(self, face: str, emo, on_jpeg):
        src = str(FACES / f"{face}.png")
        if not os.path.exists(src):
            raise FileNotFoundError(face)
        t = time.perf_counter()
        emo_arg = emo[0] if len(emo) == 1 else list(emo)
        self.sdk.setup(src, "/tmp/unused.mp4", emo=emo_arg, **ONLINE_KW)
        self.frame_idx = 0

        def on_frame(rgb):
            h, w = rgb.shape[:2]
            if max(h, w) != self.out_size:
                s = self.out_size / max(h, w)
                rgb = cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", rgb[..., ::-1], [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_q])
            on_jpeg(self.frame_idx, buf.tobytes())
            self.frame_idx += 1

        self.sdk.writer = FrameSink(on_frame)
        self.buf = np.zeros(CHUNK[0] * 640, dtype=np.float32)  # same lead-in pad as inference.py
        self.pos = 0
        self.active = True
        return (time.perf_counter() - t) * 1000

    def feed(self, pcm: np.ndarray):
        if not self.active:
            return
        self.buf = np.concatenate([self.buf, pcm])
        while self.pos + SPLIT <= len(self.buf):
            self.sdk.run_chunk(self.buf[self.pos:self.pos + SPLIT], CHUNK)
            self.pos += HOP
        if self.pos > SR * 4:  # keep the buffer small
            self.buf, self.pos = self.buf[self.pos:], 0

    def end(self):
        if not self.active:
            return
        while self.pos < len(self.buf) and not self.sdk.stop_event.is_set():
            c = self.buf[self.pos:self.pos + SPLIT]
            self.sdk.run_chunk(np.pad(c, (0, SPLIT - len(c))), CHUNK)
            self.pos += HOP
        self.sdk.close()
        self.active = False

    def hard_stop(self):
        """Thread-safe, non-blocking: tell Ditto's workers to quit now (callable from the event loop)."""
        if not self.active:
            return
        self.sdk.stop_event.set()
        for q in (self.sdk.audio2motion_queue, self.sdk.motion_stitch_queue, self.sdk.warp_f3d_queue,
                  self.sdk.decode_f3d_queue, self.sdk.putback_queue, self.sdk.writer_queue):
            try:
                q.put_nowait(None)  # wake workers blocked in get(timeout=1)
            except Exception:
                pass

    def interrupt(self):
        """Blocking join; run on the GPU thread before the next setup() so old workers never
        see the fresh stop_event that setup() creates."""
        if not self.active:
            return
        self.hard_stop()
        for th in self.sdk.thread_list:
            th.join()
        self.active = False


async def serve(r: Renderer, host: str, port: int, token: str = ""):
    """Many clients may stay connected (one per teammate's media server); the GPU renders one
    utterance at a time and the latest `start` wins. The previous owner gets {"type": "preempted"}
    and finishes its turn voice-only. With `token`, clients must connect to /?token=<token>."""
    import secrets
    from urllib.parse import parse_qs, urlparse

    import websockets

    gpu = concurrent.futures.ThreadPoolExecutor(1)  # all Ditto calls in order on one thread
    loop = asyncio.get_running_loop()
    run = lambda f, *a: loop.run_in_executor(gpu, f, *a)  # noqa: E731
    out: asyncio.Queue = asyncio.Queue()
    st = {"owner": None, "utt": -1, "t0": 0.0, "first": None, "frames": 0, "live": None, "fed": 0}

    def on_jpeg(tok, utt):
        def cb(i, jpg):
            loop.call_soon_threadsafe(out.put_nowait, (tok, utt, i, jpg))
        return cb

    async def send(ws, payload):
        try:
            await ws.send(payload)
        except Exception:  # noqa: BLE001 - owner went away; its handler cleans up
            pass

    async def sender():
        while True:
            tok, utt, i, jpg = await out.get()
            if tok is not st["live"] or st["owner"] is None:
                continue
            if i == 0:
                st["first"] = (time.perf_counter() - st["t0"]) * 1000
                print(f"[ditto] utt {utt} first frame {st['first']:.0f}ms after start, "
                      f"{st['fed'] / 16000:.2f}s audio received by then", flush=True)
            st["frames"] = i + 1
            await send(st["owner"], HEADER.pack(utt, i, time.time() * 1000) + jpg)

    async def finish(ws, tok, utt):
        await run(r.end)
        while not out.empty():
            await asyncio.sleep(0.005)
        if tok is st["live"]:
            await send(ws, json.dumps({"type": "done", "utt": utt, "frames": st["frames"],
                                       "first_frame_ms": round(st["first"] or -1)}))

    async def stop_current():
        st["live"] = None
        r.hard_stop()
        await run(r.interrupt)

    async def handler(ws):
        if token:
            given = parse_qs(urlparse(ws.request.path).query).get("token", [""])[0]
            if not secrets.compare_digest(given, token):
                await ws.close(4401, "missing or wrong renderer token")
                return
        print(f"[ditto] client connected ({ws.remote_address})", flush=True)
        try:
            async for msg in ws:
                if isinstance(msg, bytes):
                    if st["owner"] is ws and st["live"] is not None:
                        st["fed"] += len(msg) // 4
                        run(r.feed, np.frombuffer(msg, dtype="<f4").copy())
                    continue
                m = json.loads(msg)
                typ = m.get("type")
                if typ == "faces":
                    await ws.send(json.dumps({"type": "faces", "faces": r.faces()}))
                elif typ == "start":
                    prev, prev_utt = st["owner"], st["utt"]
                    if prev is not None and prev is not ws and st["live"] is not None:
                        await send(prev, json.dumps({"type": "preempted", "utt": prev_utt}))
                    await stop_current()
                    tok = object()
                    st.update(owner=ws, utt=int(m["utt"]), t0=time.perf_counter(), first=None, frames=0,
                              live=tok, fed=0)
                    try:
                        ms = await run(r.begin, m["face"], m.get("emo", [4]), on_jpeg(tok, st["utt"]))
                    except FileNotFoundError as e:
                        st["live"] = None
                        await ws.send(json.dumps({"type": "error", "msg": f"unknown face {e}"}))
                        continue
                    await ws.send(json.dumps({"type": "started", "utt": st["utt"], "setup_ms": round(ms)}))
                elif typ == "end":
                    if st["owner"] is ws:
                        asyncio.create_task(finish(ws, st["live"], st["utt"]))
                elif typ == "interrupt":
                    if st["owner"] is ws:
                        await stop_current()
                        await ws.send(json.dumps({"type": "interrupted", "utt": st["utt"]}))
        finally:
            if st["owner"] is ws:
                st["owner"] = None
                await stop_current()
            print("[ditto] client disconnected", flush=True)

    asyncio.create_task(sender())
    async with websockets.serve(handler, host, port, max_size=2**24, compression=None,
                                ping_interval=20, ping_timeout=20):
        print(f"[ditto] serving ws://{host}:{port}{' (token required)' if token else ''}", flush=True)
        await asyncio.Future()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--size", type=int, default=512)
    ap.add_argument("--jpeg-q", type=int, default=80)
    a = ap.parse_args()
    token = os.environ.get("DITTO_TOKEN", "")  # set by render/serve_public.sh; required when exposed
    r = Renderer(a.size, a.jpeg_q)
    r.warm()
    asyncio.run(serve(r, a.host, a.port, token))


if __name__ == "__main__":
    main()
