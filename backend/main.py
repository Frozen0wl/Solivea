"""Solivea backend: API for the virtual patient web app.

Each exam is graded in the background while it runs (grader.py); /end returns the scored
report, which is stored per device (reports.py) and feeds the real history and statistics.
"""

import asyncio
import os
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Literal

from fastapi import FastAPI, HTTPException, UploadFile
from pydantic import BaseModel, Field

import cases_api
import exam
import grader
import llm
import patient
import persona
import remote_stt
import reports
import stt

app = FastAPI(title="Solivea API")
# Hosted site: recordings go to the Mac's GPU Whisper when its worker is connected (remote_stt.py).
app.include_router(remote_stt.router)
# Case creator: draft a new patient with Opus, review, save, photo -> avatar (cases_api.py).
app.include_router(cases_api.router)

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

@app.get("/api/health")
def health():
    return {"ok": True, "llm": llm.PROVIDER, "model": llm.MODEL,
            "stt": "mac" if remote_stt.connected() else f"server ({stt.MODEL})"}


@app.on_event("shutdown")
async def _close_patients():
    for s in LIVE.values():
        await s["llm"].close()


@app.get("/api/history")
def history(device: str | None = None, limit: int = 10):
    return reports.history(device, limit)


@app.get("/api/stats")
def stats(device: str | None = None):
    return reports.stats(device)


@app.get("/api/reports/{rid}")
def get_report(rid: str):
    r = FINISHED.get(rid) or reports.get(rid)
    if not r:
        raise HTTPException(404, "Unknown report")
    return r


# --- Live sessions -----------------------------------------------------------

EXAM_SECONDS = 18 * 60
LIVE: dict[str, dict] = {}
FINISHED: dict[str, dict] = {}  # reports of ended sessions, so a second /end returns the same one
ENDING: dict[str, asyncio.Task] = {}  # sessions being graded right now
# Each live session holds one Claude CLI process on the owner's subscription.
# Cap how many can run at once and close the ones nobody talks to any more.
MAX_LIVE = int(os.environ.get("MAX_LIVE_SESSIONS", "4"))
IDLE_SECONDS = int(os.environ.get("SESSION_IDLE_SECONDS", "600"))


async def _close(sid: str) -> None:
    s = LIVE.pop(sid, None)
    if s:
        await s["llm"].close()
        await s["grader"].close()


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
    device: str | None = Field(default=None, max_length=64)  # random id from the browser; no accounts
    case_id: str = Field(default=persona.DEFAULT_CASE, max_length=64)  # built-in or made with the case creator
    mood: str | None = Field(default=None, max_length=20)  # practice only: the patient's starting emotion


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
    try:
        case = persona.load_case(body.case_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, f"Unknown case {body.case_id!r}")
    builtin = persona.case_path(body.case_id).parent == persona.CASES
    # A generated case can contain wrong medicine: exams use only reviewed or self-tested cases.
    if body.mode == "exam" and not cases_api.selftest_ok(case, builtin):
        raise HTTPException(403, "This case has not passed its self-test yet, so it can be used in Practice only.")
    mood = body.mood if body.mode == "practice" and body.mood in persona.MOODS else None
    patient_llm = llm.PatientLLM(persona.system_prompt(case, body.difficulty, mood))
    exam_grader = grader.Grader(case)
    # Both CLIs boot while the student reads the door note.
    await asyncio.gather(patient_llm.start(), exam_grader.start())
    LIVE[sid] = {
        "case": case,
        "llm": patient_llm,
        "grader": exam_grader,
        "device": body.device,
        "t0": time.monotonic(),
        "id": sid,
        "mode": body.mode,
        "difficulty": body.difficulty,
        "camera": body.camera,
        "door_note": case["door_note"],
        "title": case["title"],
        "avatar": case.get("avatar"),
        "reveal": re.compile(case["reveal_pattern"], re.I | re.S) if case.get("reveal_pattern") else None,
        "duration_sec": EXAM_SECONDS if body.mode == "exam" else None,
        "started_at": datetime.now().isoformat(),
        "turns": [],
        "hidden_fact_found": False,
        "last_active": time.monotonic(),
    }
    s = LIVE[sid]
    return {**{k: s[k] for k in ("id", "mode", "difficulty", "door_note", "duration_sec", "title", "avatar")},
            "sheet": reception_sheet(case)}


def reception_sheet(case: dict) -> dict:
    """What the student may know before the talk: the reception form, nothing from the history.
    Vitals are left out on purpose: the student measures them with the bedside tools."""
    sheet = case.get("patient_sheet") or {}
    age = None
    try:
        born = datetime.strptime(sheet.get("date_of_birth", ""), "%Y-%m-%d")
        today = datetime.now()
        age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    except ValueError:
        pass
    return {"name": sheet.get("name"), "date_of_birth": sheet.get("date_of_birth"), "age": age,
            "sex": sheet.get("sex"), "reason_for_visit": sheet.get("reason_for_visit"), "door_note": case["door_note"]}


# States from pipeline/web/src/lib/studentEmotion.ts (trained classifier). "calm" adds nothing.
STUDENT_NOTES = {
    "smiling": "Doctor is smiling",
    "sad": "Doctor looks sad",
    "anxious": "Doctor looks worried",
    "surprised": "Doctor looks surprised",
    "frustrated": "Doctor looks irritated",
}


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
    return await _patient_turn(s, body.text, face_note(body.student) + body.text, body.student)


class ToolIn(BaseModel):
    tool: str = Field(max_length=32)
    region: str | None = Field(default=None, max_length=32)  # abdomen only
    student: dict | None = None


@app.get("/api/tools")
def tools():
    return exam.catalogue()


@app.post("/api/sessions/{sid}/tool")
async def use_tool(sid: str, body: ToolIn):
    """Bedside tool: the reading comes from the case file (shown to the student only); the patient
    gets what he feels and reacts to it."""
    s = LIVE.get(sid)
    if not s:
        raise HTTPException(404, "Unknown session")
    try:
        used = exam.use(s["case"], body.tool, body.region)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    out = await _patient_turn(s, f"[{used['label']}]", face_note(body.student) + used["message"], body.student,
                              tool=used)
    return {**out, "tool": used["tool"], "region": used["region"], "label": used["label"], "reading": used["reading"]}


async def _patient_turn(s: dict, you: str, prompt: str, student: dict | None, tool: dict | None = None) -> dict:
    s["last_active"] = time.monotonic()
    case = s["case"]
    try:
        raw, ms = await s["llm"].ask(prompt)
        raw, pose = split_gesture(raw)
        text, emotion = llm.parse(raw, case["emotions"], case["default_emotion"])
        if not text:
            raise ValueError("empty reply")
        source = llm.PROVIDER
    except Exception as ex:  # LLM down: keep the demo alive with the scripted patient
        print(f"LLM failed ({ex!r}), using scripted patient")
        text, emotion, _ = patient.reply(you, s["difficulty"])
        ms, source, pose = None, "scripted", None
    s["turns"].append({"you": you, "patient": text, "emotion": emotion, "pose": pose, "student": student,
                       **({"tool": tool["tool"], "label": tool["label"], "reading": tool["reading"]} if tool else {})})
    # tags this exchange in the background; an examination is shown to the grader as what the doctor did
    s["grader"].add(len(s["turns"]), f"(examines: {tool['label']})" if tool else you, text, emotion)
    s["hidden_fact_found"] |= bool(s["reveal"] and s["reveal"].search(text))
    return {"reply": text, "emotion": emotion, "pose": pose, "llm_ms": ms, "source": source}


@app.post("/api/sessions/{sid}/abandon")
async def abandon_session(sid: str):
    """The talk screen closed without "End" (reload, tab closed, presentation went back): free the
    exam room right away instead of after IDLE_SECONDS. No report is written. Sent as a beacon."""
    if sid in LIVE and sid not in ENDING:
        await _close(sid)
    return {"ok": True}


@app.post("/api/sessions/{sid}/end")
async def end_session(sid: str):
    # The exam timer and the End button can race: a second call gets the same report.
    if sid in FINISHED:
        return FINISHED[sid]
    if sid in ENDING:
        return await asyncio.shield(ENDING[sid])
    s = LIVE.pop(sid, None)
    if not s:
        r = reports.get(sid)
        if r:
            return r
        raise HTTPException(404, "Unknown session")
    ENDING[sid] = asyncio.create_task(_grade(s))
    try:
        return await asyncio.shield(ENDING[sid])
    finally:
        ENDING.pop(sid, None)


async def _grade(s: dict) -> dict:
    duration = round(time.monotonic() - s["t0"])
    await s["llm"].close()
    tags = await s["grader"].finish()  # waits a few seconds at most for the last tags
    report = reports.build(s, tags, duration)
    FINISHED[s["id"]] = report
    reports.save(report, s["device"])
    return report
