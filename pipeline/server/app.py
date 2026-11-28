"""Patient media server (runs on the laptop).

  speak(text segments, emotion) -> Voxtral TTS stream -> browser (audio, immediately)
                                                     +-> Ditto renderer (via SSH tunnel) -> browser (frames)

Browser WebSocket /ws/patient?patient=mark[&token=...]   (token required when MEDIA_TOKEN is set)
  in  (JSON)  {"type": "speak", "turn": 3, "segments": [{"text": "...", "emotion": "anxious"}], "final": true}
              several "speak" messages may share a turn (sentence streaming from an LLM); the turn's face
              and emotion are fixed by its first segment, later segments only change the voice tag.
              {"type": "interrupt"}
  out (JSON)  {"type": "status", "video": bool}
              {"type": "turn_start", "turn", "emotion", "face_url", "idle_url" | null, "video": bool}
              {"type": "turn_end", "turn", "interrupted": bool, "metrics": {...}}
              {"type": "video_lost", "turn"}   renderer taken by another user mid-turn; audio continues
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

from emotions import EmotionSet  # noqa: E402
from server.ditto_link import DittoLink  # noqa: E402
from server.fer import CLASSES as FER_CLASSES, FER  # noqa: E402
from server.tts import VoxtralTTS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("patient")

FACES = ROOT / "assets" / "faces"
IDLE = ROOT / "assets" / "idle"
SCENARIOS = ROOT / "scenarios"
# Renderer: local SSH tunnel by default, or the box's public endpoint: wss://<host>.trycloudflare.com/?token=<DITTO_TOKEN>
DITTO_URL = os.environ.get("DITTO_URL", "ws://127.0.0.1:8765")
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

tts = VoxtralTTS()
fer = FER()
ditto = DittoLink(DITTO_URL)
sessions: set["Session"] = set()
_utt_counter = iter(range(1, 1 << 31))  # renderer utterance ids: unique across sessions and reconnects


def _token_ok(given: str | None) -> bool:
    return not MEDIA_TOKEN or (given is not None and secrets.compare_digest(given, MEDIA_TOKEN))


def require_token(request: Request):
    if not _token_ok(request.query_params.get("token") or request.headers.get("x-media-token")):
        raise HTTPException(401, "missing or wrong media token")


def load_scenario(pid: str) -> dict:
    return json.loads((SCENARIOS / f"{pid}.json").read_text())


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

    ditto.on_frame, ditto.on_event, ditto.on_status = on_frame, on_event, on_status
    ditto.start()


@app.get("/media/patients", dependencies=[Depends(require_token)])
def patients():
    out = []
    for p in sorted(SCENARIOS.glob("*.json")):
        sc = json.loads(p.read_text())
        emos = EmotionSet.from_scenario(sc.get("emotions"))
        baked = {f.stem for f in (FACES / sc["id"]).glob("*.png")}
        keys = {n: emos.face_key(n, baked) for n in emos.all()}
        out.append({"id": sc["id"], "name": sc["name"], "default_emotion": sc.get("default_emotion", "neutral"),
                    "emotions": {n: f"/faces/{sc['id']}/{k}.png" for n, k in keys.items()},
                    "idle": {n: idle_url(sc["id"], k) for n, k in keys.items()}})
    return out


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
    return {"video": ditto.available, "renderer": DITTO_URL_SAFE}


class Session:
    def __init__(self, ws: WebSocket, pid: str):
        self.ws, self.pid = ws, pid
        sc = load_scenario(pid)
        self.voice = sc.get("voice_id", "voice_485")
        self.emos = EmotionSet.from_scenario(sc.get("emotions"))
        self.baked = {f.stem for f in (FACES / pid).glob("*.png")}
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
                await self.start_turn(turn, segs[0].get("emotion"))
            for seg in segs:
                await self.segments.put(seg)
            if m.get("final", True):
                await self.segments.put(None)

    async def start_turn(self, turn: int, emotion: str | None):
        e = self.emos.resolve(emotion)
        face = self.emos.face_key(e.name, self.baked)
        self.turn, self.cancelled = turn, False
        self.segments = asyncio.Queue()
        self.video_done = asyncio.Event()
        self.metrics = {"_t0": time.perf_counter()}
        self.ditto_utt = next(_utt_counter)
        video = ditto.available and await ditto.begin(self.ditto_utt, f"{self.pid}/{face}", e.ditto)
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
                async for pcm in tts.stream(seg["text"], self.voice, e.voice):
                    if self.cancelled:
                        return
                    if "tts_first_audio_ms" not in self.metrics:
                        self.metrics["tts_first_audio_ms"] = round((time.perf_counter() - self.metrics["_t0"]) * 1000)
                    audio_s += len(pcm) / 24000
                    log.debug("turn %s +%.0fms audio=%.2fs", turn, (time.perf_counter() - self.metrics["_t0"]) * 1000, audio_s)
                    await self.send_bytes(AUDIO + pcm.astype("<f4").tobytes())
                    if video:
                        await ditto.feed(pcm)
            if video:
                await ditto.end()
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
                await ditto.interrupt()
            await self.send_json({"type": "error", "msg": str(ex)})
            await self.send_json({"type": "turn_end", "turn": turn, "interrupted": True,
                                  "metrics": {"error": str(ex)[:200]}})
        finally:
            if self.turn == turn:
                self.segments = None  # next speak without a turn id starts a new turn

    async def interrupt(self, silent: bool = False):
        if self.worker is None or self.worker.done():
            self.segments = None
            return
        self.cancelled = True
        self.worker.cancel()
        await ditto.interrupt()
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
