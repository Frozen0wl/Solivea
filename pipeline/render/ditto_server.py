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
    start may carry "expr_from": "mark/anxious"   morph from that emotion's expression (morph mode)
    text {"type": "expr", "face": "mark/sad"}      morph to another emotion mid-utterance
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
import core.atomic_components.motion_stitch as _ms  # noqa: E402
import stream_pipeline_online as spo  # noqa: E402

_LIP = np.zeros((21, 3), np.float32)
_LIP[[6, 12, 14, 17, 19, 20]] = 1  # Ditto's lip keypoints (from its own ctrl_vad)
_LIP = _LIP.reshape(1, -1)


def _ctrl_vad_lips(x_d_info, dst, alpha):
    """Ditto's ctrl_vad computes a lip-only mask but then blends the *whole* expression toward the photo
    (killing blinks, gaze and emotion in pauses). Blend only the lips: alpha=1 -> driven by speech,
    alpha=0 -> the photo's (closed) mouth."""
    a = _LIP * alpha + (1 - _LIP)
    x_d_info["exp"] = x_d_info["exp"] * a + dst["exp"] * (1 - a)
    return x_d_info


_ms.ctrl_vad = _ctrl_vad_lips


class LipGate:
    """Per-frame voice activity from the utterance audio -> how much the lips follow the speech model.
    Frame i covers audio samples [i*640, (i+1)*640) at 16 kHz. Audio arrives before its frames are
    generated, so the gate can open slightly *before* a sound (look-ahead) and close after it."""

    OPEN_AHEAD, HOLD = 1, 3   # frames: open 40 ms before speech, keep open 120 ms after

    def __init__(self):
        self.rms: list[float] = []
        self.rest = np.zeros(0, np.float32)
        self.peak = 0.0
        self.cur = 0.0

    def feed(self, pcm: np.ndarray):
        x = np.concatenate([self.rest, pcm])
        n = len(x) // 640
        for k in range(n):
            r = float(np.sqrt(np.mean(x[k * 640:(k + 1) * 640] ** 2)))
            self.rms.append(r)
            self.peak = max(self.peak, r)
        self.rest = x[n * 640:]

    def _speech(self, k: int) -> bool:
        return 0 <= k < len(self.rms) and self.rms[k] > max(0.01, 0.1 * self.peak)

    def __call__(self, fid: int) -> float:
        target = 1.0 if any(self._speech(k) for k in range(fid - self.HOLD, fid + self.OPEN_AHEAD + 1)) else 0.0
        self.cur += (target - self.cur) * (0.6 if target > self.cur else 0.35)  # open fast, close a bit softer
        return self.cur

HEADER = struct.Struct("<IId")
SR = 16000
CHUNK = (3, 5, 2)                       # Ditto online chunking (frames of 40 ms)
SPLIT = int(sum(CHUNK) * 0.04 * SR) + 80  # 6480 samples per hubert window
HOP = CHUNK[1] * 640                     # 3200 samples = 5 frames
# DITTO_STEPS: diffusion steps of the motion model per chunk (10 = upstream online default; fewer = faster)
ONLINE_KW = dict(online_mode=True, overlap_v2=70, sampling_timesteps=int(os.environ.get("DITTO_STEPS", "10")))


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
# Expression offsets extracted from a photo come out weaker than the photo. While talking, Ditto's own
# emotion-driven motion adds expression, so a small boost is enough; at rest (silence, idle loops) the
# offset is all there is, so it needs more. Blended by the lip gate's speech activity.
EXPR_GAIN_TALK = float(os.environ.get("DITTO_EXPR_GAIN_TALK", "1.15"))
EXPR_GAIN_REST = float(os.environ.get("DITTO_EXPR_GAIN_REST", "1.7"))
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
        self.lips: LipGate | None = None
        # expression morph (keypoint offsets from the patient's neutral photo): from -> to, eased
        self.ex_from: np.ndarray | None = None
        self.ex_to: np.ndarray | None = None
        self.ex_start, self.ex_frames = 0, 15  # 15 frames = 0.6 s
        self.ex_cur: np.ndarray | None = None
        self.last_fid = -1
        self.turn: dict[int, float] = {}  # frame -> how far from the photo's pose (drives sharpening)

    def set_expr(self, start: np.ndarray | None, target: np.ndarray, from_fid: int = 0):
        """Morph the expression offset from `start` (or the current one) to `target` over ex_frames."""
        self.ex_from = (self.ex_cur if start is None and self.ex_cur is not None else
                        start if start is not None else target).copy()
        self.ex_to = target
        self.ex_start = from_fid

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
        self.last_fid = fid
        self.turn[fid] = max(abs(c["yaw"]), 1.4 * abs(c["pitch"]), 1.2 * abs(c["roll"]))
        self.turn.pop(fid - 200, None)
        out = {"delta_pitch": BASE_PITCH + c["pitch"], "delta_yaw": c["yaw"], "delta_roll": c["roll"]}
        speech = 1.0
        if self.lips is not None:
            speech = a = self.lips(fid)
            if a < 0.999:
                out["vad_alpha"] = a  # mouth closes to the photo's in pauses (patched ctrl_vad: lips only)
        if abs(c["gaze_x"]) > 0.05 or abs(c["gaze_y"]) > 0.05:
            d = np.zeros((1, 63), np.float32)  # same keypoints/scales as Ditto's own _eye_delta
            dx, dy = c["gaze_x"], c["gaze_y"]
            d[0, 33] += dx * (0.0007 if dx > 0 else 0.001)
            d[0, 45] += dx * (0.001 if dx > 0 else 0.0007)
            d[0, 34] += dy * -0.001
            d[0, 46] += dy * -0.001
            out["delta_exp"] = d
        if self.ex_to is not None:
            x = min(1.0, max(0.0, (fid - self.ex_start + 1) / self.ex_frames))
            e = x * x * (3 - 2 * x)  # smoothstep: eases in and out
            self.ex_cur = self.ex_from + (self.ex_to - self.ex_from) * e
            gain = EXPR_GAIN_TALK * speech + EXPR_GAIN_REST * (1 - speech)
            out["delta_exp"] = out.get("delta_exp", 0) + self.ex_cur * gain
        return out


def sharpen(img: np.ndarray, amount: float, sigma: float = 1.2) -> np.ndarray:
    """Unsharp mask. Ditto's output is softer than the source photo (decoder at 512 px, measured ~1/3 of
    the photo's Laplacian sharpness) and gets softer the further the head turns (warping one photo):
    yaw 30 deg measured 28 vs 46 at rest. amount ~0.6 at rest, ~1.1 at 30 deg restores 85-93."""
    if amount <= 0:
        return img
    return cv2.addWeighted(img, 1 + amount, cv2.GaussianBlur(img, (0, 0), sigma), -amount, 0)


class FaceRestorer:
    """GFPGAN v1.4 (Apache-2.0) on each output frame: re-synthesizes eye/skin/hair detail that Ditto's 512 px
    decoder loses. Uses GFPGAN's network + facexlib alignment, but a fast paste-back (inverse warp + feathered
    mask) instead of the library's (~90 ms -> ~17 ms per frame on a 5090). `weight` < 1 keeps more of Ditto's
    own face (restoration smooths expression wrinkles at full strength)."""

    MODEL = Path(os.environ.get("GFPGAN_MODEL", "/var/tmp/toyi_solivea/models/gfpgan/GFPGANv1.4.pth"))

    def __init__(self, weight: float):
        import torch
        from gfpgan import GFPGANer
        self.torch, self.weight = torch, weight
        cwd = os.getcwd()
        os.chdir(self.MODEL.parent)  # facexlib downloads its detector weights relative to cwd
        try:
            g = GFPGANer(model_path=str(self.MODEL), upscale=1, arch="clean", channel_multiplier=2, bg_upsampler=None)
        finally:
            os.chdir(cwd)
        # fp16 collapses GFPGAN's output (measured: flat brown face); bf16 keeps the range and is ~1.6x faster
        # than fp32. Self-test at startup and fall back to fp32 if the output range collapses.
        self.dtype = torch.bfloat16
        self.net = g.gfpgan.to(self.dtype).eval()
        with torch.no_grad():
            probe = torch.linspace(-1, 1, 512 * 512 * 3, device="cuda").reshape(1, 3, 512, 512)
            yp = self.net(probe.to(self.dtype), return_rgb=False, weight=0.5, randomize_noise=False)[0].float()
        if not torch.isfinite(yp).all() or float(yp.max() - yp.min()) < 1.0:
            print("[ditto] GFPGAN bf16 self-test failed, using fp32", flush=True)
            self.dtype = torch.float32
            self.net = self.net.float()
        self.helper = g.face_helper
        self.template = np.asarray(self.helper.face_template, np.float32)  # FFHQ 5-point template at 512 px
        self.det_lock, self.net_lock = threading.Lock(), threading.Lock()
        self.lm, self.lm_idx = None, -10
        self.rejected = 0
        m = np.zeros((512, 512), np.float32)
        m[24:-24, 24:-24] = 1
        self.mask = cv2.GaussianBlur(m, (0, 0), 14)  # feathered edge in aligned-face space

    DETECT_EVERY = 3  # frames; the head moves little in 120 ms, landmarks are reused in between

    def reset(self):
        """New utterance: forget cached landmarks."""
        with self.det_lock:
            self.lm, self.lm_idx = None, -10

    def __call__(self, bgr: np.ndarray, idx: int) -> np.ndarray:
        h = self.helper
        with self.det_lock:  # facexlib helper keeps state: one detection at a time
            if self.lm is None or abs(idx - self.lm_idx) >= self.DETECT_EVERY:
                h.clean_all()
                h.read_image(bgr)
                if h.get_face_landmarks_5(only_center_face=True, eye_dist_threshold=5) > 0:
                    self.lm, self.lm_idx = h.all_landmarks_5[0].copy(), idx
            lm = self.lm
        if lm is None:
            return bgr
        M = cv2.estimateAffinePartial2D(lm, self.template, method=cv2.LMEDS)[0]
        face = cv2.warpAffine(bgr, M, (512, 512), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
        t = self.torch
        x = t.from_numpy(face[..., ::-1].copy()).permute(2, 0, 1).to("cuda", t.float32).div(127.5).sub(1)[None]
        with self.net_lock, t.no_grad():
            y = self.net(x.to(self.dtype), return_rgb=False, weight=self.weight, randomize_noise=False)[0]  # no noise -> no flicker
            out = ((y[0].float().clamp(-1, 1) + 1) * 127.5).permute(1, 2, 0).byte().cpu().numpy()[..., ::-1]
        # guard: never ship a broken restoration (e.g. numeric collapse): fall back to Ditto's own frame
        if float(np.abs(out.astype(np.int16) - face.astype(np.int16)).mean()) > 20:
            self.rejected += 1
            return bgr
        inv = cv2.invertAffineTransform(M)
        H, W = bgr.shape[:2]
        face_back = cv2.warpAffine(out, inv, (W, H), flags=cv2.INTER_LINEAR)
        a = cv2.warpAffine(self.mask, inv, (W, H), flags=cv2.INTER_LINEAR)[..., None]
        return (face_back * a + bgr * (1 - a)).astype(np.uint8)


class Renderer:
    def __init__(self, out_size: int, jpeg_q: int, sharpen_base: float = 0.6, sharpen_per_deg: float = 0.017,
                 restore: float = 0.0, lip_gate: bool = True):
        t = time.perf_counter()
        self.sdk = spo.StreamSDK("./checkpoints/ditto_cfg/v0.4_hubert_cfg_pytorch.pkl",
                                 "./checkpoints/ditto_pytorch")
        self.out_size, self.jpeg_q = out_size, jpeg_q
        self.sharpen_base, self.sharpen_per_deg = sharpen_base, sharpen_per_deg
        self.lip_gate = lip_gate
        self.lips = None
        self.morph = os.environ.get("DITTO_MORPH", "1") != "0"
        self._exp: dict[str, np.ndarray] = {}
        self.restorer = FaceRestorer(restore) if restore > 0 else None
        self.post = concurrent.futures.ThreadPoolExecutor(2)  # restore/sharpen/encode off Ditto's writer thread
        self.post_futs: list = []
        if self.restorer:
            print(f"[ditto] face restoration on (GFPGAN v1.4, weight {restore})", flush=True)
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
        self._exp = {k: v for k, v in self._exp.items() if not k.startswith(pid + "/")}
        return {"face": face, "size": [img.shape[1], img.shape[0]]}

    REG_KW = dict(max_dim=1920, n_frames=-1, crop_scale=2.3, crop_vx_ratio=0, crop_vy_ratio=-0.125, crop_flag_do_rot=True)

    def expr(self, face: str) -> np.ndarray | None:
        """Expression offset of a face photo relative to its patient's neutral photo (keypoint space)."""
        pid, emo = _split_face(face)
        if emo == "neutral":
            return np.zeros((1, 63), np.float32)
        if face not in self._exp:
            src, ref = FACES / pid / f"{emo}.png", FACES / pid / "neutral.png"
            if not src.exists() or not ref.exists():
                return None
            e = self.sdk.avatar_registrar(str(src), **self.REG_KW)["x_s_info_lst"][0]["exp"].reshape(1, 63)
            n = self.sdk.avatar_registrar(str(ref), **self.REG_KW)["x_s_info_lst"][0]["exp"].reshape(1, 63)
            self._exp[face] = (e - n).astype(np.float32)
        return self._exp[face]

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
    def begin(self, face: str, emo, on_jpeg, pose=None, expr_from: str | None = None):
        pid, _ = _split_face(face)
        src = str(FACES / f"{face}.png")
        if not os.path.exists(src):
            raise FileNotFoundError(face)
        # morph mode: always animate the neutral photo and move it into the expression (offset eased from
        # the previous emotion), so emotion changes are continuous instead of a cut/crossfade between photos
        target = self.expr(face) if self.morph else None
        start = None
        if target is not None:
            src = str(FACES / pid / "neutral.png")
            if expr_from:
                try:
                    start = self.expr(expr_from)
                except ValueError:
                    start = None
        t = time.perf_counter()
        emo_arg = emo[0] if len(emo) == 1 else list(emo)
        self.sdk.setup(src, "/tmp/unused.mp4", emo=emo_arg, **ONLINE_KW)
        # head pose / gaze: Ditto asks for per-frame control kwargs in order, from its motion thread
        self.pose = PoseCtrl(pose)
        if target is not None:
            self.pose.set_expr(start if start is not None else target, target)
        self.lips = LipGate() if self.lip_gate else None
        self.pose.lips = self.lips
        self.sdk._get_ctrl_info = self.pose
        self.frame_idx = 0

        if self.restorer is not None:
            self.restorer.reset()
        self.post_futs = []

        def finish(rgb, idx, turned):
            h, w = rgb.shape[:2]
            if max(h, w) != self.out_size:
                s = self.out_size / max(h, w)
                rgb = cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
            bgr = np.ascontiguousarray(rgb[..., ::-1])
            if self.restorer is not None:
                bgr = self.restorer(bgr, idx)
            if self.sharpen_base > 0:
                # with restoration the detail is already back: only a light, angle-scaled touch
                base = self.sharpen_base * (0.35 if self.restorer else 1.0)
                bgr = sharpen(bgr, min(1.3, base + self.sharpen_per_deg * turned * (0.5 if self.restorer else 1.0)))
            ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_q])
            on_jpeg(idx, buf.tobytes())  # may arrive slightly out of order; clients place frames by index

        def on_frame(rgb):
            idx = self.frame_idx
            self.frame_idx += 1
            self.post_futs.append(self.post.submit(finish, rgb, idx, self.pose.turn.get(idx, 0.0)))

        self.sdk.writer = FrameSink(on_frame)
        self.buf = np.zeros(CHUNK[0] * 640, dtype=np.float32)  # same lead-in pad as inference.py
        self.pos = 0
        self.active = True
        return (time.perf_counter() - t) * 1000

    def change_expr(self, face: str):
        """Mid-utterance emotion change: morph from the current expression to this face's (frames not yet made)."""
        if not self.active or not self.morph:
            return
        t = self.expr(face)
        if t is not None:
            self.pose.set_expr(None, t, self.pose.last_fid + 1)

    def feed(self, pcm: np.ndarray):
        if not self.active:
            return
        if self.lips is not None:
            self.lips.feed(pcm)  # before run_chunk: frames are generated only after their audio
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
        concurrent.futures.wait(self.post_futs)  # all frames encoded and handed out before "done"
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
            st["frames"] = max(st["frames"], i + 1)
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
                try:
                    m = json.loads(msg)
                except ValueError:
                    continue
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
                elif typ == "expr":
                    # live emotion change for the current utterance (morph mode)
                    if st["owner"] is ws and st["live"] is not None:
                        try:
                            await run(r.change_expr, m["face"])
                        except Exception as e:  # noqa: BLE001 - never drop the client over this
                            print(f"[ditto] expr change failed: {e!r}", flush=True)
                elif typ == "pose":
                    # live head/gaze target for the current utterance (affects frames not yet rendered)
                    if st["owner"] is ws and st["live"] is not None:
                        r.pose.set_live(m)
                elif typ == "start":
                    prev, prev_utt = st["owner"], st["utt"]
                    # tell whoever owned the live utterance (another client, or another session of the same
                    # media server) that it lost the face, so it can finish voice-only instead of freezing
                    if prev is not None and st["live"] is not None and (prev is not ws or prev_utt != int(m["utt"])):
                        await send(prev, json.dumps({"type": "preempted", "utt": prev_utt}))
                    await stop_current()
                    tok = object()
                    st.update(owner=ws, utt=int(m["utt"]), t0=time.perf_counter(), first=None, frames=0,
                              live=tok, fed=0)
                    try:
                        ms = await run(r.begin, m["face"], m.get("emo", [4]), on_jpeg(tok, st["utt"]),
                                       m.get("pose"), m.get("expr_from"))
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
    ap.add_argument("--no-lip-gate", action="store_true", help="let lips follow the model in pauses too")
    ap.add_argument("--restore", type=float, default=float(os.environ.get("DITTO_RESTORE", "0")),
                    help="GFPGAN face restoration weight 0..1 (0 = off; needs gfpgan, see ops/setup_render_box.sh)")
    a = ap.parse_args()
    token = os.environ.get("DITTO_TOKEN", "")  # set by render/serve_public.sh; required when exposed
    r = Renderer(a.size, a.jpeg_q, sharpen_base=a.sharpen, restore=a.restore, lip_gate=not a.no_lip_gate)
    r.warm()
    asyncio.run(serve(r, a.host, a.port, token))


if __name__ == "__main__":
    main()
