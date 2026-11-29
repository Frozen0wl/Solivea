"""Patient media server (runs on the laptop).

  speak(text segments, emotion) -> Voxtral TTS stream -> browser (audio, immediately)
                                                     +-> Ditto renderer (via SSH tunnel) -> browser (frames)

Browser WebSocket /ws/patient?patient=mark[&token=...]   (token required when MEDIA_TOKEN is set)
  in  (JSON)  {"type": "speak", "turn": 3, "segments": [{"text": "...", "emotion": "anxious"}], "final": true}
              several "speak" messages may share a turn (sentence streaming from an LLM); the turn's face
              and emotion are fixed by its first segment, later segments only change the voice tag.
              speak may carry "pose": preset name | {"yaw":..} | keyframes (see server/gestures.py), held for the turn
              {"type": "gesture", "pose": "nod", "seconds": 2, "emotion": "sad", "turn"?}   silent head/eye move
              {"type": "pose", "pose": "look_away_left" | {"yaw": -15, ...}}   live target for the current turn
              {"type": "voice", "voice": {"provider": "elevenlabs", "id": "...", "model"?: "eleven_v3"}}  session override
              {"type": "interrupt"}
  out (JSON)  {"type": "status", "video": bool}
              {"type": "turn_start", "turn", "emotion", "face_url", "idle_url" | null, "video": bool}
              {"type": "turn_end", "turn", "interrupted": bool, "metrics": {...}}
              {"type": "video_lost", "turn"}   renderer taken by another user mid-turn; audio continues
              {"type": "turn_face", "turn", "emotion", "face_url", "idle_url"}   emotion changed mid-turn
              {"type": "error", "msg"}
  out (bin)   0x01 + float32 PCM 24 kHz mono (audio, in order)
              0x02 + u32 turn + u32 frame + JPEG (frame i plays at turn audio time i*40 ms)

Run:  uvicorn server.app:app --port 8100   (from pipeline/, with .env in the repo root)
      (:8000 is the app backend in backend/; this server keeps to /media, /ws, /faces, /idle)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import struct
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT.parent / ".env")

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from avatar.normalize import ManyFaces, NoFace, normalize  # noqa: E402
from emotions import EmotionSet  # noqa: E402
from server.gestures import PRESETS, to_keys, to_live  # noqa: E402
from server.ditto_link import DittoLink  # noqa: E402
from server.fer import CLASSES as FER_CLASSES, FER  # noqa: E402
from server.tempo import faster  # noqa: E402
from server.tts import EL_MODELS, VOXTRAL_VOICES, ElevenLabsTTS, VoxtralTTS, voice_of  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("patient")

FACES = ROOT / "assets" / "faces"
IDLE = ROOT / "assets" / "idle"
SCENARIOS = ROOT / "scenarios"
# Renderer: local SSH tunnel by default, or the box's public endpoint: wss://<host>.trycloudflare.com/?token=<DITTO_TOKEN>
DITTO_URL = os.environ.get("DITTO_URL", "ws://127.0.0.1:8765")
# optional backup renderer(s), comma-separated: used when DITTO_URL can't be reached
# patient speech tempo (1.0 = as the TTS made it); stretched without changing the pitch, see tempo.py
SPEECH_RATE = float(os.environ.get("SPEECH_RATE", "1.15"))
DITTO_URL_FALLBACK = [u.strip() for u in os.environ.get("DITTO_URL_FALLBACK", "").split(",") if u.strip()]
DITTO_URL_SAFE = DITTO_URL.split("?")[0]  # never echo the renderer token
# Set when the server is shared publicly (ops/share.sh): every TTS turn costs API credits and the
# renderer is single-tenant, so the WebSocket and /media API then require ?token= (or X-Media-Token).
MEDIA_TOKEN = os.environ.get("MEDIA_TOKEN", "")
AUDIO, FRAME = b"\x01", b"\x02"
FRAME_HDR = struct.Struct("<II")

app = FastAPI(title="Solivea patient media")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.mount("/faces", StaticFiles(directory=FACES), name="faces")
IDLE.mkdir(parents=True, exist_ok=True)
app.mount("/idle", StaticFiles(directory=IDLE), name="idle")


def idle_url(pid: str, face: str) -> str | None:
    """Pre-baked idle loop (render/bake_idle.py) for this face, if any."""
    return f"/idle/{pid}/{face}.mp4" if (IDLE / pid / f"{face}.mp4").exists() else None

voxtral = VoxtralTTS()
eleven = ElevenLabsTTS() if os.environ.get("ELEVENLABS_API_KEY") else None


def _check_voice(v) -> dict:
    if not isinstance(v, dict) or v.get("provider") not in ("elevenlabs", "voxtral") or not NAME_ANY.match(str(v.get("id", ""))):
        raise ValueError('voice must be {"provider": "elevenlabs"|"voxtral", "id": "...", "model"?: "..."}')
    if v.get("model") and v["model"] not in EL_MODELS:
        raise ValueError(f"model must be one of {list(EL_MODELS)}")
    return {"provider": v["provider"], "id": v["id"], **({"model": v["model"]} if v.get("model") else {})}


async def speech(text: str, voice: dict, emotion, fallback_voxtral: str):
    """Stream one sentence in the patient's voice. ElevenLabs failures before any audio (quota, network)
    fall back to Voxtral so the patient never goes silent."""
    if voice["provider"] == "elevenlabs" and eleven is not None:
        got_audio = False
        try:
            async for pcm in eleven.stream(text, voice["id"], emotion.voice, voice.get("model"), emotion.name):
                got_audio = True
                yield pcm
            return
        except Exception as ex:  # noqa: BLE001
            if got_audio:
                raise
            log.warning("ElevenLabs failed (%s); falling back to Voxtral", ex)
    vid = voice["id"] if voice["provider"] == "voxtral" else fallback_voxtral
    async for pcm in voxtral.stream(text, vid, emotion.voice):
        yield pcm
fer = FER()
ditto = DittoLink(DITTO_URL, DITTO_URL_FALLBACK)
sessions: set["Session"] = set()
_utt_counter = iter(range(1, 1 << 31))  # renderer utterance ids: unique across sessions and reconnects


def _token_ok(given: str | None) -> bool:
    return not MEDIA_TOKEN or (given is not None and secrets.compare_digest(given, MEDIA_TOKEN))


def require_token(request: Request):
    if not _token_ok(request.query_params.get("token") or request.headers.get("x-media-token")):
        raise HTTPException(401, "missing or wrong media token")


def load_scenario(pid: str) -> dict:
    return json.loads((SCENARIOS / f"{pid}.json").read_text())


NAME = re.compile(r"^[a-z0-9_-]{1,32}$")
NAME_ANY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _check_name(kind: str, v: str):
    if not NAME.match(v or ""):
        raise HTTPException(400, f"{kind} must match [a-z0-9_-]{{1,32}}")


async def sync_with_renderer() -> dict:
    """Two-way sync of characters with the shared renderer, so every teammate's media server sees the
    same patients: pull faces/metadata we don't have, push ours the renderer doesn't have."""
    if not ditto.available:
        return {"renderer": False}
    remote = await ditto.faces()
    rfaces, rmeta = set(remote.get("faces", [])), remote.get("meta", {})
    pulled, pushed = [], []
    for pid, meta in rmeta.items():
        if NAME.match(pid) and not (SCENARIOS / f"{pid}.json").exists():
            (SCENARIOS / f"{pid}.json").write_text(json.dumps({**meta, "id": pid}, indent=2))
            pulled.append(f"{pid}.json")
    for face in rfaces:
        pid, emo = face.split("/")
        dst = FACES / pid / f"{emo}.png"
        if NAME.match(pid) and NAME.match(emo) and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(await ditto.get_face(face))
            pulled.append(face)
    for sc in SCENARIOS.glob("*.json"):
        pid = sc.stem
        if pid not in rmeta and NAME.match(pid):
            await ditto.put_meta(pid, json.loads(sc.read_text()))
            pushed.append(f"{pid}.json")
        for f in (FACES / pid).glob("*.png"):
            if f"{pid}/{f.stem}" not in rfaces and NAME.match(f.stem):
                try:
                    await ditto.put_face(f"{pid}/{f.stem}", f.read_bytes())
                    pushed.append(f"{pid}/{f.stem}")
                except ValueError as e:
                    log.warning("renderer refused %s/%s: %s", pid, f.stem, e)
    if pulled or pushed:
        log.info("renderer sync: pulled %s, pushed %s", pulled, pushed)
    return {"renderer": True, "pulled": pulled, "pushed": pushed}


@app.on_event("startup")
async def _startup():
    async def on_frame(utt, idx, jpg):
        for s in list(sessions):
            if s.ditto_utt == utt and not s.cancelled:
                await s.on_frame(s.turn, idx, jpg)

    async def on_event(m):
        for s in list(sessions):
            await s.on_ditto_event(m)

    async def on_status(up):
        for s in list(sessions):
            if not up:
                s.video_done.set()  # renderer gone mid-turn: finish the turn voice-only
            await s.send_json({"type": "status", "video": up})

    async def on_connect():
        try:
            await sync_with_renderer()
        except Exception as e:  # noqa: BLE001
            log.warning("renderer sync failed: %s", e)

    ditto.on_frame, ditto.on_event, ditto.on_status = on_frame, on_event, on_status
    ditto.on_connect = on_connect
    ditto.start()


@app.get("/media/patients", dependencies=[Depends(require_token)])
def patients():
    out = []
    for p in sorted(SCENARIOS.glob("*.json")):
        sc = json.loads(p.read_text())
        emos = EmotionSet.from_scenario(sc.get("emotions"))
        baked = {f.stem for f in (FACES / sc["id"]).glob("*.png")}
        try:
            keys = {n: emos.face_key(n, baked) for n in emos.all()}
        except KeyError:
            continue  # no neutral face uploaded yet
        out.append({"id": sc["id"], "name": sc["name"], "default_emotion": sc.get("default_emotion", "neutral"),
                    "voice": voice_of(sc),
                    "emotions": {n: f"/faces/{sc['id']}/{k}.png" for n, k in keys.items()},
                    "idle": {n: idle_url(sc["id"], k) for n, k in keys.items()}})
    return out


@app.post("/media/patients", dependencies=[Depends(require_token)])
async def create_patient(request: Request):
    """Create or update a patient: {"id", "name", "voice_id"?, "default_emotion"?, "appearance"?, "emotions"?}.
    Then upload at least a neutral face with PUT /media/patients/{id}/faces/neutral."""
    body = await request.json()
    pid = body.get("id", "")
    _check_name("id", pid)
    path = SCENARIOS / f"{pid}.json"
    sc = json.loads(path.read_text()) if path.exists() else {}
    if "voice" in body:
        try:
            body["voice"] = _check_voice(body["voice"])
        except ValueError as e:
            raise HTTPException(400, str(e))
    sc.update({k: v for k, v in body.items() if k in ("name", "age", "occupation", "voice_id", "voice", "appearance",
                                                       "personality", "default_emotion", "emotions")})
    sc["id"] = pid
    sc.setdefault("name", pid.title())
    sc.setdefault("voice_id", "voice_485")
    try:
        EmotionSet.from_scenario(sc.get("emotions"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    for e in sc.get("emotions") or []:
        _check_name("emotion", e.get("name", ""))
    path.write_text(json.dumps(sc, indent=2))
    renderer = False
    if ditto.available:
        await ditto.put_meta(pid, sc)
        renderer = True
    return {"patient": sc, "renderer": renderer}


@app.put("/media/patients/{pid}/faces/{emotion}", dependencies=[Depends(require_token)])
async def put_face(pid: str, emotion: str, request: Request, normalize_photo: bool = True):
    """Upload a face for one emotion (body = the image). Any photo works: the face is found, straightened
    and cropped to head-and-shoulders (set normalize_photo=false for an already framed portrait).
    Only "neutral" is required; other emotions fall back to it (Ditto still adds the expression)."""
    _check_name("patient id", pid)
    _check_name("emotion", emotion)
    if not (SCENARIOS / f"{pid}.json").exists():
        raise HTTPException(404, f"create the patient first: POST /media/patients {{\"id\": \"{pid}\"}}")
    data = await request.body()
    if not data or len(data) > 15_000_000:
        raise HTTPException(400, "send one image (max 15 MB) as the request body")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "not an image")
    info: dict = {}
    if normalize_photo:
        try:
            img, info = await asyncio.to_thread(normalize, img, 768)
        except (NoFace, ManyFaces) as e:
            raise HTTPException(422, str(e))
    ok, png = cv2.imencode(".png", img)
    dst = FACES / pid / f"{emotion}.png"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(png.tobytes())
    renderer: str = "down (still image only; synced when it reconnects)"
    if ditto.available:
        try:
            await ditto.put_face(f"{pid}/{emotion}", png.tobytes())
            renderer = "ok"
        except ValueError as e:
            renderer = f"refused: {e}"
    return {"face_url": f"/faces/{pid}/{emotion}.png", "renderer": renderer,
            "normalize": {k: v for k, v in info.items() if k != "A"}}


LIBRARY = ROOT / "voices.json"  # ElevenLabs library voices added by the team (shared via git)


def _library() -> list[dict]:
    try:
        return json.loads(LIBRARY.read_text())
    except (FileNotFoundError, ValueError):
        return []


@app.get("/media/voices", dependencies=[Depends(require_token)])
async def media_voices():
    """Voices for the picker: the ElevenLabs account's voices, library voices the team added, Voxtral presets,
    ElevenLabs models and quota."""
    el, quota = [], None
    if eleven is not None:
        try:
            el, quota = await eleven.voices(), await eleven.quota()
        except Exception as e:  # noqa: BLE001
            log.warning("could not list ElevenLabs voices: %s", e)
    return {"default_provider": "elevenlabs" if eleven else "voxtral", "elevenlabs": el,
            "elevenlabs_library": _library() if eleven else [], "voxtral": VOXTRAL_VOICES,
            "elevenlabs_models": EL_MODELS, "elevenlabs_quota": quota}


@app.post("/media/voices", dependencies=[Depends(require_token)])
async def add_library_voice(request: Request):
    """Add a voice from the public ElevenLabs library: {"id": "<voice id>"} or {"url": "https://elevenlabs.io/voices/<id>"}.
    Stored in pipeline/voices.json; the account itself is not changed (library voices work for TTS directly)."""
    if eleven is None:
        raise HTTPException(400, "ELEVENLABS_API_KEY is not set")
    body = await request.json()
    vid = (body.get("id") or "").strip() or (body.get("url") or "").rstrip("/").split("/")[-1].split("?")[0]
    if not NAME_ANY.match(vid):
        raise HTTPException(400, "give a voice id or an elevenlabs.io/voices/<id> link")
    lib = _library()
    if any(v["id"] == vid for v in lib):
        return {"voice": next(v for v in lib if v["id"] == vid), "added": False}
    info = await eleven.lookup_library(vid)
    if info is None:
        raise HTTPException(404, f"voice {vid} not found in the ElevenLabs voice library")
    lib.append(info)
    LIBRARY.write_text(json.dumps(lib, indent=2) + "\n")
    return {"voice": info, "added": True}


@app.post("/media/sync", dependencies=[Depends(require_token)])
async def media_sync():
    """Pull characters other teammates added to the shared renderer (also runs on every reconnect)."""
    try:
        return await sync_with_renderer()
    except (ConnectionError, ValueError) as e:
        raise HTTPException(503, str(e))


@app.get("/media/presets")
def media_presets():
    return {"poses": PRESETS, "fields": ["yaw", "pitch", "roll", "gaze_x", "gaze_y"],
            "signs": "viewer's view: +yaw head to viewer's right, +pitch chin down, +roll tilt to viewer's right, "
                     "+gaze_x eyes to viewer's right, +gaze_y eyes up (down capped at -15)"}


@app.post("/media/fer", dependencies=[Depends(require_token)])
async def media_fer(request: Request):
    """Student webcam: body = JPEG face crop (the browser crops with MediaPipe). Returns 8 class probabilities."""
    data = await request.body()
    if not data or len(data) > 2_000_000:
        raise HTTPException(400, "send one JPEG face crop as the request body")
    t = time.perf_counter()
    try:
        probs = await asyncio.to_thread(fer.predict_jpeg, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"classes": FER_CLASSES, "probs": probs, "ms": round((time.perf_counter() - t) * 1000, 1)}


@app.get("/media/status", dependencies=[Depends(require_token)])
def status():
    return {"video": ditto.available, "renderer": ditto.active}


async def _silence(seconds: float):
    """Silent audio for gesture turns: the browser and Ditto treat it like speech, so video stays in sync."""
    n = int(seconds * 24000)
    for i in range(0, n, 4800):
        yield np.zeros(min(4800, n - i), np.float32)


class Session:
    def __init__(self, ws: WebSocket, pid: str):
        self.ws, self.pid = ws, pid
        sc = load_scenario(pid)
        self.voice = voice_of(sc)                         # patient's voice (may be overridden per session)
        self.voxtral_voice = sc.get("voice_id", "voice_485")  # fallback if ElevenLabs fails
        self.last_face: str | None = None  # expression shown last, so the next turn morphs from it
        self.emos = EmotionSet.from_scenario(sc.get("emotions"))
        self.turn = -1
        self.ditto_utt = -1
        self.cancelled = False
        self.segments: asyncio.Queue | None = None
        self.worker: asyncio.Task | None = None
        self.video_done: asyncio.Event = asyncio.Event()
        self.metrics: dict = {}
        self.send_lock = asyncio.Lock()

    async def send_json(self, m):
        async with self.send_lock:
            await self.ws.send_text(json.dumps(m))

    async def send_bytes(self, b):
        async with self.send_lock:
            await self.ws.send_bytes(b)

    async def on_frame(self, utt, idx, jpg):
        if idx == 0:
            self.metrics["first_frame_ms"] = round((time.perf_counter() - self.metrics["_t0"]) * 1000)
        await self.send_bytes(FRAME + FRAME_HDR.pack(utt, idx) + jpg)

    async def on_ditto_event(self, m):
        if m.get("utt") == self.ditto_utt and m["type"] in ("done", "interrupted"):
            self.metrics["frames"] = m.get("frames")
            self.video_done.set()
        elif m.get("utt") == self.ditto_utt and m["type"] == "preempted":
            # someone else's media server took the shared renderer: finish this turn voice-only
            self.metrics["preempted"] = True
            self.video_done.set()
            await self.send_json({"type": "video_lost", "turn": self.turn})
        elif m["type"] == "error":
            log.warning("renderer error: %s", m)
            self.video_done.set()

    async def handle(self, m: dict):
        if m["type"] == "interrupt":
            await self.interrupt()
        elif m["type"] == "voice":
            # session-only voice override (preview); persist with POST /media/patients {"id", "voice"}
            self.voice = _check_voice(m.get("voice"))
            await self.send_json({"type": "voice", "voice": self.voice})
        elif m["type"] == "pose":
            if self.worker is not None and not self.worker.done():
                await ditto.pose(to_live(m.get("pose")))
        elif m["type"] == "gesture":
            seconds = max(0.5, min(10.0, float(m.get("seconds", 2.0))))
            keys = to_keys(m.get("pose", "nod"), seconds)
            turn = int(m.get("turn", self.turn + 1))
            if turn <= self.turn:
                turn = self.turn + 1
            await self.interrupt(silent=True)
            await self.start_turn(turn, m.get("emotion"), keys)
            await self.segments.put({"silence": seconds})
            await self.segments.put(None)
        elif m["type"] == "speak":
            segs = [x for x in m.get("segments", []) if x.get("text", "").strip()]
            turn = int(m.get("turn", self.turn + 1 if self.segments is None else self.turn))
            if turn == self.turn and self.segments is None:
                log.info("dropping segments for closed/interrupted turn %s", turn)
                return
            if turn < self.turn:
                return
            if turn != self.turn:
                if not segs:
                    return
                await self.interrupt(silent=True)
                await self.start_turn(turn, segs[0].get("emotion"), to_keys(m.get("pose")))
            for seg in segs:
                await self.segments.put(seg)
            if m.get("final", True):
                await self.segments.put(None)

    async def start_turn(self, turn: int, emotion: str | None, pose: list[dict] | None = None):
        e = self.emos.resolve(emotion)
        baked = {f.stem for f in (FACES / self.pid).glob("*.png")}  # faces may be added at runtime
        face = self.emos.face_key(e.name, baked)
        self.turn, self.cancelled = turn, False
        self.segments = asyncio.Queue()
        self.video_done = asyncio.Event()
        self.metrics = {"_t0": time.perf_counter()}
        self.ditto_utt = next(_utt_counter)
        expr_from = f"{self.pid}/{self.last_face}" if self.last_face else None
        video = ditto.available and await ditto.begin(self.ditto_utt, f"{self.pid}/{face}", e.ditto, pose, expr_from)
        self.last_face, self.turn_face = face, face
        if not video:
            self.video_done.set()
        await self.send_json({"type": "turn_start", "turn": turn, "emotion": e.name,
                              "face_url": f"/faces/{self.pid}/{face}.png", "idle_url": idle_url(self.pid, face),
                              "video": video})
        self.worker = asyncio.create_task(self.run_turn(turn, video))

    async def run_turn(self, turn: int, video: bool):
        audio_s = 0.0
        try:
            while (seg := await self.segments.get()) is not None:
                e = self.emos.resolve(seg.get("emotion"))
                if "silence" not in seg and seg.get("emotion"):
                    await self._maybe_change_face(turn, e, video)
                source = (_silence(seg["silence"]) if "silence" in seg
                          else faster(speech(seg["text"], self.voice, e, self.voxtral_voice), SPEECH_RATE))
                async for pcm in source:
                    if self.cancelled:
                        return
                    if "tts_first_audio_ms" not in self.metrics:
                        self.metrics["tts_first_audio_ms"] = round((time.perf_counter() - self.metrics["_t0"]) * 1000)
                    audio_s += len(pcm) / 24000
                    log.debug("turn %s +%.0fms audio=%.2fs", turn, (time.perf_counter() - self.metrics["_t0"]) * 1000, audio_s)
                    await self.send_bytes(AUDIO + pcm.astype("<f4").tobytes())
                    if video:
                        await ditto.feed(pcm, self.ditto_utt)
            if video:
                await ditto.end(self.ditto_utt)
                try:
                    await asyncio.wait_for(self.video_done.wait(), timeout=audio_s + 5)
                except asyncio.TimeoutError:
                    log.warning("turn %s: renderer did not finish", turn)
            self.metrics["audio_s"] = round(audio_s, 2)
            m = {k: v for k, v in self.metrics.items() if not k.startswith("_")}
            log.info("turn %s metrics %s", turn, m)
            await self.send_json({"type": "turn_end", "turn": turn, "interrupted": False, "metrics": m})
        except asyncio.CancelledError:
            raise
        except Exception as ex:  # noqa: BLE001
            log.exception("turn %s failed", turn)
            if video:
                await ditto.interrupt(self.ditto_utt)
            await self.send_json({"type": "error", "msg": str(ex)})
            await self.send_json({"type": "turn_end", "turn": turn, "interrupted": True,
                                  "metrics": {"error": str(ex)[:200]}})
        finally:
            if self.turn == turn:
                self.segments = None  # next speak without a turn id starts a new turn

    async def _maybe_change_face(self, turn: int, e, video: bool):
        """A later sentence of the turn has another emotion: morph the face mid-turn (renderer) and tell the
        browser, so the idle loop after the turn matches the last expression."""
        baked = {f.stem for f in (FACES / self.pid).glob("*.png")}
        face = self.emos.face_key(e.name, baked)
        if face == self.turn_face:
            return
        self.turn_face = self.last_face = face
        if video:
            await ditto.expr(f"{self.pid}/{face}", self.ditto_utt)
        await self.send_json({"type": "turn_face", "turn": turn, "emotion": e.name,
                              "face_url": f"/faces/{self.pid}/{face}.png", "idle_url": idle_url(self.pid, face)})

    async def interrupt(self, silent: bool = False):
        if self.worker is None or self.worker.done():
            self.segments = None
            return
        self.cancelled = True
        self.worker.cancel()
        await ditto.interrupt(self.ditto_utt)
        self.segments = None
        if not silent:
            await self.send_json({"type": "turn_end", "turn": self.turn, "interrupted": True, "metrics": {}})


@app.websocket("/ws/patient")
async def ws_patient(ws: WebSocket, patient: str = "mark", token: str | None = None):
    await ws.accept()  # accept first: a pre-accept close reaches the browser as a bare 403/1006
    if not _token_ok(token):
        await ws.close(code=4401, reason="missing or wrong media token")
        return
    if not (SCENARIOS / f"{patient}.json").exists():
        await ws.close(code=4404, reason=f"unknown patient {patient}")
        return
    s = Session(ws, patient)
    sessions.add(s)
    await s.send_json({"type": "status", "video": ditto.available})
    try:
        while True:
            raw = await ws.receive_text()
            try:
                await s.handle(json.loads(raw))
            except WebSocketDisconnect:
                raise
            except Exception as ex:  # noqa: BLE001
                log.exception("bad message %r", raw[:200])
                await s.send_json({"type": "error", "msg": f"bad message: {ex}"})
    except WebSocketDisconnect:
        pass
    finally:
        await s.interrupt(silent=True)
        sessions.discard(s)


# built web demo (pipeline/web/dist) served at / when present
_dist = ROOT / "web" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
