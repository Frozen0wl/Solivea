"""Solivea backend: API for the virtual patient web app.

History and statistics are mock data for now; they will come from stored
session results once the talk and results screens exist.
"""

import asyncio
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import FastAPI, HTTPException, UploadFile
from pydantic import BaseModel, Field

import llm
import patient
import persona
import remote_stt
import stt

app = FastAPI(title="Solivea API")
# Hosted site: recordings go to the Mac's GPU Whisper when its worker is connected (remote_stt.py).
app.include_router(remote_stt.router)

# Load Whisper in the background at startup so the first question isn't slow.
threading.Thread(target=stt.warm_up, daemon=True).start()


@app.post("/api/transcribe")
async def transcribe(audio: UploadFile):
    data = await audio.read()
    if not data:
        raise HTTPException(400, "Empty audio")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "Recording too long")
    t0 = time.perf_counter()
    remote = await remote_stt.transcribe(data)
    if remote is not None:
        text, _ = remote
        engine = "mac"
    else:
        text, _ = await asyncio.to_thread(stt.transcribe, data)
        engine = "server"
    return {"text": text, "ms": round((time.perf_counter() - t0) * 1000), "engine": engine}

_now = datetime.now()

SESSIONS = [
    {
        "id": "s5",
        "mode": "exam",
        "title": "Man, 47, chest pain since last night",
        "difficulty": "medium",
        "emotion": None,
        "started_at": (_now - timedelta(hours=3)).isoformat(),
        "duration_min": 17,
        "score": 78,
        "hidden_fact_found": True,
    },
    {
        "id": "s4",
        "mode": "practice",
        "title": "Chest pain after a heavy meal",
        "difficulty": "hard",
        "emotion": "anxious",
        "started_at": (_now - timedelta(days=1, hours=2)).isoformat(),
        "duration_min": 12,
        "score": 64,
        "hidden_fact_found": False,
    },
    {
        "id": "s3",
        "mode": "practice",
        "title": "Chest pain after a heavy meal",
        "difficulty": "medium",
        "emotion": "downplaying",
        "started_at": (_now - timedelta(days=2)).isoformat(),
        "duration_min": 14,
        "score": 71,
        "hidden_fact_found": True,
    },
    {
        "id": "s2",
        "mode": "practice",
        "title": "Chest pain after a heavy meal",
        "difficulty": "easy",
        "emotion": "calm",
        "started_at": (_now - timedelta(days=4)).isoformat(),
        "duration_min": 9,
        "score": 58,
        "hidden_fact_found": False,
    },
    {
        "id": "s1",
        "mode": "practice",
        "title": "Chest pain after a heavy meal",
        "difficulty": "easy",
        "emotion": "calm",
        "started_at": (_now - timedelta(days=6)).isoformat(),
        "duration_min": 11,
        "score": 52,
        "hidden_fact_found": False,
    },
]


@app.get("/api/health")
def health():
    return {"ok": True, "llm": llm.PROVIDER, "model": llm.MODEL,
            "stt": "mac" if remote_stt.connected() else f"server ({stt.MODEL})"}


@app.on_event("shutdown")
async def _close_patients():
    for s in LIVE.values():
        await s["llm"].close()


@app.get("/api/history")
def history(limit: int = 10):
    return SESSIONS[:limit]


@app.get("/api/stats")
def stats():
    n = len(SESSIONS)
    chronological = list(reversed(SESSIONS))
    return {
        "sessions": n,
        "minutes": sum(s["duration_min"] for s in SESSIONS),
        "avg_score": round(sum(s["score"] for s in SESSIONS) / n) if n else 0,
        "hidden_fact_rate": round(100 * sum(s["hidden_fact_found"] for s in SESSIONS) / n) if n else 0,
        "score_trend": [s["score"] for s in chronological],
        "most_missed": ["Medication", "Family history", "Alcohol & smoking"],
    }


# --- Live sessions -----------------------------------------------------------

EXAM_SECONDS = 18 * 60
LIVE: dict[str, dict] = {}
# Each live session holds one Claude CLI process on the owner's subscription.
# Cap how many can run at once and close the ones nobody talks to any more.
MAX_LIVE = int(os.environ.get("MAX_LIVE_SESSIONS", "4"))
IDLE_SECONDS = int(os.environ.get("SESSION_IDLE_SECONDS", "600"))


async def _close(sid: str) -> None:
    s = LIVE.pop(sid, None)
    if s:
        await s["llm"].close()


async def _reap_idle() -> None:
    while True:
        await asyncio.sleep(30)
        now = time.monotonic()
        for sid in [k for k, s in LIVE.items() if now - s["last_active"] > IDLE_SECONDS]:
            await _close(sid)


@app.on_event("startup")
async def _start_reaper():
    asyncio.create_task(_reap_idle())


class SessionIn(BaseModel):
    mode: Literal["exam", "practice"] = "exam"
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    camera: bool = False


class TurnIn(BaseModel):
    text: str = Field(max_length=2000)
    # Latest webcam reading from the browser, e.g. {"state": "tense", "eyeContact": false}.
    # Not used by the mock patient; the LLM patient will put it into its prompt.
    student: dict | None = None


@app.post("/api/sessions")
async def create_session(body: SessionIn):
    if len(LIVE) >= MAX_LIVE:
        raise HTTPException(503, "All exam rooms are busy. Please try again in a few minutes.")
    sid = uuid.uuid4().hex
    case = persona.load_case()
    patient_llm = llm.PatientLLM(persona.system_prompt(case, body.difficulty))
    await patient_llm.start()  # CLI boots while the student reads the door note
    LIVE[sid] = {
        "case": case,
        "llm": patient_llm,
        "id": sid,
        "mode": body.mode,
        "difficulty": body.difficulty,
        "camera": body.camera,
        "door_note": case["door_note"],
        "duration_sec": EXAM_SECONDS if body.mode == "exam" else None,
        "started_at": datetime.now().isoformat(),
        "turns": [],
        "hidden_fact_found": False,
        "last_active": time.monotonic(),
    }
    s = LIVE[sid]
    return {k: s[k] for k in ("id", "mode", "difficulty", "door_note", "duration_sec")}


# States from pipeline/web/src/lib/studentEmotion.ts (trained classifier). "calm" adds nothing.
STUDENT_NOTES = {
    "smiling": "Doctor is smiling",
    "sad": "Doctor looks sad",
    "anxious": "Doctor looks worried",
    "surprised": "Doctor looks surprised",
    "frustrated": "Doctor looks irritated",
}
HIDDEN_FACT = re.compile(r"(twin|brother).{0,60}heart attack|heart attack.{0,60}(twin|brother)", re.I | re.S)


def face_note(student: dict | None) -> str:
    """Only clear, lasting signals go to the patient; calm faces add nothing."""
    if not student:
        return ""
    parts = []
    if student.get("state") in STUDENT_NOTES:
        parts.append(STUDENT_NOTES[student["state"]])
    if student.get("eyeContact") is False:
        parts.append("avoids eye contact")
    return f"[{', '.join(parts)}] " if parts else ""


# Head gestures the patient may add to its emotion tag: "[sad|look_down] text".
# Allowed names live in persona.GESTURES (presets of the Ditto renderer, pipeline/server/gestures.py).
GESTURES = set(persona.GESTURES)
_FIRST_TAG = re.compile(r"\[\s*[a-zA-Z_ ]+?\s*(?:\|\s*[a-zA-Z_]+\s*)?\]")
_GESTURE_TAG = re.compile(r"^(\s*\[\s*[a-zA-Z_ ]+?)\s*\|\s*([a-zA-Z_]+)\s*\]")


def split_gesture(raw: str) -> tuple[str, str | None]:
    """'[sad|look_down] text' -> ('[sad] text', 'look_down'). Unknown gestures are dropped.

    Text before the first tag is dropped too: the model once wrote a planning note first
    ("Garbled -> ask to repeat.\n\n[neutral|tilt_right] Sorry..."), which must not be spoken.
    Done before llm.parse, which only understands '[emotion]' and cuts at a second tag.
    """
    first = _FIRST_TAG.search(raw)
    if first and first.start() > 0:
        print(f"[turn] dropped text before the tag: {raw[:first.start()].strip()[:80]!r}")
        raw = raw[first.start():]
    m = _GESTURE_TAG.match(raw)
    if not m:
        return raw, None
    pose = m.group(2).lower()
    return m.group(1) + "]" + raw[m.end():], (pose if pose in GESTURES else None)


@app.post("/api/sessions/{sid}/turn")
async def turn(sid: str, body: TurnIn):
    s = LIVE.get(sid)
    if not s:
        raise HTTPException(404, "Unknown session")
    s["last_active"] = time.monotonic()
    case = s["case"]
    try:
        raw, ms = await s["llm"].ask(face_note(body.student) + body.text)
        raw, pose = split_gesture(raw)
        text, emotion = llm.parse(raw, case["emotions"], case["default_emotion"])
        if not text:
            raise ValueError("empty reply")
        source = llm.PROVIDER
    except Exception as ex:  # LLM down: keep the demo alive with the scripted patient
        print(f"LLM failed ({ex!r}), using scripted patient")
        text, emotion, _ = patient.reply(body.text, s["difficulty"])
        ms, source, pose = None, "scripted", None
    s["turns"].append({"you": body.text, "patient": text, "emotion": emotion, "pose": pose, "student": body.student})
    s["hidden_fact_found"] |= bool(HIDDEN_FACT.search(text))
    return {"reply": text, "emotion": emotion, "pose": pose, "llm_ms": ms, "source": source}


@app.post("/api/sessions/{sid}/end")
async def end_session(sid: str):
    s = LIVE.get(sid)
    if not s:
        raise HTTPException(404, "Unknown session")
    await _close(sid)
    return {"questions": len(s["turns"]), "hidden_fact_found": s["hidden_fact_found"]}
