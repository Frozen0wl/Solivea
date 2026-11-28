"""Solivea backend: API for the virtual patient web app.

History and statistics are mock data for now; they will come from stored
session results once the talk and results screens exist.
"""

from datetime import datetime, timedelta

from fastapi import FastAPI

app = FastAPI(title="Solivea API")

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
