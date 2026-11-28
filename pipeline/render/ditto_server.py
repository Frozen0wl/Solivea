"""Real-time talking-head renderer: Ditto (antgroup/ditto-talkinghead, Apache-2.0) behind a WebSocket.

Runs on a lab GPU box (RTX 5090). Media servers reach it through an SSH tunnel, or through the
box's own Cloudflare tunnel (render/serve_public.sh) with DITTO_TOKEN set: wss://<host>/?token=<token>.

Protocol (several clients may connect; one utterance renders at a time and the latest start wins):
  client -> server
    text {"type": "start", "utt": int, "face": "mark/anxious", "emo": [2, 4]}
    binary  float32 little-endian PCM, 16 kHz mono (any chunk size, faster than real time is fine)
    text {"type": "end"}          flush: render the rest of the audio
    text {"type": "interrupt"}    drop everything for the current utterance
    text {"type": "pose", "yaw"?, "pitch"?, "roll"?, "gaze_x"?, "gaze_y"?}   live head/gaze target (degrees)
    start may carry "pose": [{"t": s, "yaw": .., ...}, ...]   keyframed head/gaze for the utterance
    text {"type": "faces", "req"?}                     list faces + patient metadata
    text {"type": "put_face", "face": "lisa/neutral", "png_b64": ...}   add/replace a character face
    text {"type": "put_meta", "patient": "lisa", "meta": {...}}         store patient metadata
    text {"type": "get_face", "face": "lisa/neutral"}                   fetch a face image (base64 PNG)
  server -> client
    binary  HEADER (utt u32, frame u32, server_ms f64) + JPEG frame, 25 fps timeline
    text {"type": "started", "utt", "setup_ms"} | {"type": "done", "utt", "frames", "first_frame_ms"}
    text {"type": "faces", "faces": [...], "meta": {...}} | {"type": "error", "msg", "req"?}
    text {"type": "face_added" | "meta_saved" | "face_png", "req", ...}
    text {"type": "preempted", "utt"}   another client started; finish this utterance voice-only

Frame i of an utterance belongs at audio time i * 40 ms; the client schedules playback.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import base64
import os
import re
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


POSE_KEYS = ("yaw", "pitch", "roll", "gaze_x", "gaze_y")
POSE_LIMITS = {"yaw": 35.0, "pitch": 25.0, "roll": 25.0, "gaze_x": 30.0, "gaze_y": 25.0}  # degrees
BASE_PITCH = 2.0  # Ditto's default overall_ctrl_info adds delta_pitch=2; keep it
NAME = re.compile(r"^[a-z0-9_-]{1,32}$")
MAX_IMAGE_BYTES = 6_000_000
MAX_PATIENTS = 40


def _split_face(face: str) -> tuple[str, str]:
    parts = face.split("/")
    if len(parts) != 2 or not all(NAME.match(x) for x in parts):
        raise ValueError("face must be '<patient>/<emotion>' with a-z 0-9 _ - only")
    return parts[0], parts[1]


def _clip(name: str, v) -> float:
    lim = POSE_LIMITS[name]
    low = -15.0 if name == "gaze_y" else -lim  # eyes further down than ~-15 read as closed eyes
    return float(max(low, min(lim, float(v))))


class PoseCtrl:
    """Per-frame head pose / gaze offsets for Ditto, eased toward step targets so turns look natural.

    keys: [{"t": seconds, "yaw": deg, "pitch": deg, "roll": deg, "gaze_x": deg, "gaze_y": deg}, ...]
          each key sets the target from its time on (missing fields keep the previous target).
    Signs (checked visually, as the viewer sees it): +yaw head turns to viewer's right; +pitch chin down;
    +roll head tilts to viewer's right; +gaze_x eyes to viewer's right; +gaze_y eyes up (down capped at -15).
    Turning the head alone keeps the eyes on the camera (Ditto's gaze correction); add gaze to look away.
    """

    def __init__(self, keys=None, tau_s: float = 0.22):
        self.steps: list[tuple[int, dict]] = []
        tgt = {k: 0.0 for k in POSE_KEYS}
        for k in sorted(keys or [], key=lambda k: float(k.get("t", 0))):
            tgt = {**tgt, **{n: _clip(n, k[n]) for n in POSE_KEYS if n in k}}
            self.steps.append((int(round(float(k.get("t", 0)) * 25)), dict(tgt)))
        self.cur = {k: 0.0 for k in POSE_KEYS}
        self.alpha = float(1 - np.exp(-0.04 / max(tau_s, 0.04)))
        self.live: dict | None = None
        self.turn: dict[int, float] = {}  # frame -> how far from the photo's pose (drives sharpening)

    def set_live(self, target: dict):
        """New target from the next generated frame (frames already rendered are not affected)."""
        base = self.live or (self.steps[-1][1] if self.steps else {k: 0.0 for k in POSE_KEYS})
        self.live = {**base, **{n: _clip(n, target[n]) for n in POSE_KEYS if n in target}}

    def __call__(self, fid: int) -> dict:
        target = self.live
        if target is None:
            target = {k: 0.0 for k in POSE_KEYS}
            for f, t in self.steps:
                if f <= fid:
                    target = t
        for k in POSE_KEYS:
            self.cur[k] += self.alpha * (target[k] - self.cur[k])
        c = self.cur
        self.turn[fid] = max(abs(c["yaw"]), 1.4 * abs(c["pitch"]), 1.2 * abs(c["roll"]))
        self.turn.pop(fid - 200, None)
        out = {"delta_pitch": BASE_PITCH + c["pitch"], "delta_yaw": c["yaw"], "delta_roll": c["roll"]}
        if abs(c["gaze_x"]) > 0.05 or abs(c["gaze_y"]) > 0.05:
            d = np.zeros((1, 63), np.float32)  # same keypoints/scales as Ditto's own _eye_delta
            dx, dy = c["gaze_x"], c["gaze_y"]
            d[0, 33] += dx * (0.0007 if dx > 0 else 0.001)
            d[0, 45] += dx * (0.001 if dx > 0 else 0.0007)
            d[0, 34] += dy * -0.001
            d[0, 46] += dy * -0.001
            out["delta_exp"] = d
        return out


def sharpen(img: np.ndarray, amount: float, sigma: float = 1.2) -> np.ndarray:
    """Unsharp mask. Ditto's output is softer than the source photo (decoder at 512 px, measured ~1/3 of
    the photo's Laplacian sharpness) and gets softer the further the head turns (warping one photo):
    yaw 30 deg measured 28 vs 46 at rest. amount ~0.6 at rest, ~1.1 at 30 deg restores 85-93."""
    if amount <= 0:
        return img
    return cv2.addWeighted(img, 1 + amount, cv2.GaussianBlur(img, (0, 0), sigma), -amount, 0)


class Renderer:
    def __init__(self, out_size: int, jpeg_q: int, sharpen_base: float = 0.6, sharpen_per_deg: float = 0.017):
        t = time.perf_counter()
        self.sdk = spo.StreamSDK("./checkpoints/ditto_cfg/v0.4_hubert_cfg_pytorch.pkl",
                                 "./checkpoints/ditto_pytorch")
        self.out_size, self.jpeg_q = out_size, jpeg_q
        self.sharpen_base, self.sharpen_per_deg = sharpen_base, sharpen_per_deg
        # cache avatar registration per face image: setup() then costs ~ms instead of re-detecting
        reg = self.sdk.avatar_registrar
        cache: dict = {}

        def cached(src, **kw):
            key = (src, tuple(sorted((k, str(v)) for k, v in kw.items())))
            if key not in cache:
                cache[key] = reg(src, **kw)
            return cache[key]

        self.sdk.avatar_registrar = cached
        self._reg_cache = cache
        self.pose = PoseCtrl()
        self.active = False
        print(f"[ditto] loaded in {time.perf_counter() - t:.1f}s", flush=True)

    def faces(self) -> list[str]:
        return sorted(str(p.relative_to(FACES).with_suffix("")) for p in FACES.glob("*/*.png"))

    def meta(self) -> dict:
        out = {}
        for p in FACES.glob("*/patient.json"):
            try:
                out[p.parent.name] = json.loads(p.read_text())
            except Exception:  # noqa: BLE001
                pass
        return out

    # -- character store (called on the GPU thread, so never concurrent with setup()) --
    def put_face(self, face: str, data: bytes) -> dict:
        """Validate, re-encode as PNG, register with Ditto (face must be detectable). Returns info."""
        pid, emo = _split_face(face)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("image too large")
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("not an image")
        if not (FACES / pid).exists() and len({p.parent for p in FACES.glob("*/*.png")}) >= MAX_PATIENTS:
            raise ValueError("too many patients on this renderer")
        h, w = img.shape[:2]
        if max(h, w) > 1024:  # Ditto keeps source resolution; 768 is plenty for 512 px output
            s = 1024 / max(h, w)
            img = cv2.resize(img, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
        d = FACES / pid
        d.mkdir(parents=True, exist_ok=True)
        dst = d / f"{emo}.png"
        tmp = d / f".{emo}.tmp.png"
        cv2.imwrite(str(tmp), img)
        for k in [k for k in self._reg_cache if k[0] in (str(dst), str(tmp))]:
            del self._reg_cache[k]
        try:
            self.sdk.avatar_registrar(str(tmp), max_dim=1920, n_frames=-1, crop_scale=2.3, crop_vx_ratio=0,
                                      crop_vy_ratio=-0.125, crop_flag_do_rot=True)
        except Exception as e:  # noqa: BLE001 - Ditto could not find/track a face
            tmp.unlink(missing_ok=True)
            raise ValueError(f"renderer could not use this face: {e}") from e
        finally:
            for k in [k for k in self._reg_cache if k[0] == str(tmp)]:
                del self._reg_cache[k]
        tmp.replace(dst)
        return {"face": face, "size": [img.shape[1], img.shape[0]]}

    def put_meta(self, pid: str, meta: dict):
        if not NAME.match(pid):
            raise ValueError("bad patient id")
        (FACES / pid).mkdir(parents=True, exist_ok=True)
        (FACES / pid / "patient.json").write_text(json.dumps(meta)[:20000])

    def get_face(self, face: str) -> bytes:
        pid, emo = _split_face(face)
        return (FACES / pid / f"{emo}.png").read_bytes()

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
    def begin(self, face: str, emo, on_jpeg, pose=None):
        _split_face(face)
        src = str(FACES / f"{face}.png")
        if not os.path.exists(src):
            raise FileNotFoundError(face)
        t = time.perf_counter()
        emo_arg = emo[0] if len(emo) == 1 else list(emo)
        self.sdk.setup(src, "/tmp/unused.mp4", emo=emo_arg, **ONLINE_KW)
        # head pose / gaze: Ditto asks for per-frame control kwargs in order, from its motion thread
        self.pose = PoseCtrl(pose)
        self.sdk._get_ctrl_info = self.pose
        self.frame_idx = 0

        def on_frame(rgb):
            h, w = rgb.shape[:2]
            if max(h, w) != self.out_size:
                s = self.out_size / max(h, w)
                rgb = cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
            if self.sharpen_base > 0:
                turned = self.pose.turn.get(self.frame_idx, 0.0)
                rgb = sharpen(rgb, min(1.3, self.sharpen_base + self.sharpen_per_deg * turned))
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
                req = m.get("req")  # echoed on replies so a client can match request/response
                if typ == "faces":
                    await ws.send(json.dumps({"type": "faces", "req": req, "faces": r.faces(), "meta": r.meta()}))
                elif typ in ("put_face", "put_meta", "get_face"):
                    try:
                        if typ == "put_face":
                            info = await run(r.put_face, m["face"], base64.b64decode(m["png_b64"]))
                            print(f"[ditto] added face {m['face']}", flush=True)
                            await ws.send(json.dumps({"type": "face_added", "req": req, **info}))
                        elif typ == "put_meta":
                            await run(r.put_meta, m["patient"], m.get("meta") or {})
                            await ws.send(json.dumps({"type": "meta_saved", "req": req, "patient": m["patient"]}))
                        else:
                            data = await run(r.get_face, m["face"])
                            await ws.send(json.dumps({"type": "face_png", "req": req, "face": m["face"],
                                                      "png_b64": base64.b64encode(data).decode()}))
                    except (ValueError, KeyError, FileNotFoundError) as e:
                        await ws.send(json.dumps({"type": "error", "req": req, "msg": str(e)}))
                elif typ == "pose":
                    # live head/gaze target for the current utterance (affects frames not yet rendered)
                    if st["owner"] is ws and st["live"] is not None:
                        r.pose.set_live(m)
                elif typ == "start":
                    prev, prev_utt = st["owner"], st["utt"]
                    if prev is not None and prev is not ws and st["live"] is not None:
                        await send(prev, json.dumps({"type": "preempted", "utt": prev_utt}))
                    await stop_current()
                    tok = object()
                    st.update(owner=ws, utt=int(m["utt"]), t0=time.perf_counter(), first=None, frames=0,
                              live=tok, fed=0)
                    try:
                        ms = await run(r.begin, m["face"], m.get("emo", [4]), on_jpeg(tok, st["utt"]),
                                       m.get("pose"))
                    except (FileNotFoundError, ValueError) as e:
                        st["live"] = None
                        await ws.send(json.dumps({"type": "error", "utt": st["utt"], "msg": f"unknown face {e}"}))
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
    ap.add_argument("--jpeg-q", type=int, default=92)
    ap.add_argument("--sharpen", type=float, default=0.6, help="unsharp amount at rest (0 = off); grows with head turn")
    a = ap.parse_args()
    token = os.environ.get("DITTO_TOKEN", "")  # set by render/serve_public.sh; required when exposed
    r = Renderer(a.size, a.jpeg_q, sharpen_base=a.sharpen)
    r.warm()
    asyncio.run(serve(r, a.host, a.port, token))


if __name__ == "__main__":
    main()
