"""Solivea backend: API for the virtual patient web app.

History and statistics are mock data for now; they will come from stored
session results once the talk and results screens exist.
"""

import threading
import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import FastAPI, HTTPException, UploadFile
from pydantic import BaseModel

import patient
import stt

app = FastAPI(title="Solivea API")

# Load Whisper in the background at startup so the first question isn't slow.
threading.Thread(target=stt.warm_up, daemon=True).start()


@app.post("/api/transcribe")
async def transcribe(audio: UploadFile):
    data = await audio.read()
    if not data:
        raise HTTPException(400, "Empty audio")
    suffix = ".mp4" if "mp4" in (audio.content_type or "") else ".webm"
    text, ms = stt.transcribe(data, suffix)
    return {"text": text, "ms": ms}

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
    return {"ok": True}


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


class SessionIn(BaseModel):
    mode: Literal["exam", "practice"] = "exam"
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    camera: bool = False


class TurnIn(BaseModel):
    text: str
    # Latest webcam reading from the browser, e.g. {"state": "tense", "eyeContact": false}.
    # Not used by the mock patient; the LLM patient will put it into its prompt.
    student: dict | None = None


@app.post("/api/sessions")
def create_session(body: SessionIn):
    sid = uuid.uuid4().hex[:8]
    LIVE[sid] = {
        "id": sid,
        "mode": body.mode,
        "difficulty": body.difficulty,
        "camera": body.camera,
        "door_note": "Man, 47, chest pain since last night",
        "duration_sec": EXAM_SECONDS if body.mode == "exam" else None,
        "started_at": datetime.now().isoformat(),
        "turns": [],
        "hidden_fact_found": False,
    }
    s = LIVE[sid]
    return {k: s[k] for k in ("id", "mode", "difficulty", "door_note", "duration_sec")}


@app.post("/api/sessions/{sid}/turn")
def turn(sid: str, body: TurnIn):
    s = LIVE.get(sid)
    if not s:
        raise HTTPException(404, "Unknown session")
    text, emotion, revealed = patient.reply(body.text, s["difficulty"])
    s["turns"].append({"you": body.text, "patient": text, "emotion": emotion, "student": body.student})
    s["hidden_fact_found"] |= revealed
    return {"reply": text, "emotion": emotion}


@app.post("/api/sessions/{sid}/end")
def end_session(sid: str):
    s = LIVE.get(sid)
    if not s:
        raise HTTPException(404, "Unknown session")
    return {"questions": len(s["turns"]), "hidden_fact_found": s["hidden_fact_found"]}
