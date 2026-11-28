"""Exam reports: turn the grader's per-turn tags into a scored report, store it, and compute
history and statistics per device.

Score (shown to the student with its breakdown, so "why 72?" has an answer):
  item credit      asked = 1, partial = 0.5, missed = 0; hidden items count double
  part score       weighted share of credit per part (history, safety) or share of
                   communication points met
  total            sum(part score * part weight), weights from the case's rubric
  professionalism  insulting the patient, frightening him with an unfounded diagnosis, or
                   making him walk out fails the exam: the total is capped at PRO_CAP

Reports are kept in data/reports.jsonl (one JSON object per line, gitignored). No accounts:
the browser sends a random device id; reports without one are returned but not stored.
"""

import json
import threading
from collections import Counter
from pathlib import Path

DATA = Path(__file__).parent / "data"
FILE = DATA / "reports.jsonl"
_lock = threading.Lock()

CREDIT = {"asked": 1.0, "partial": 0.5, "missed": 0.0}
RANK = {"missed": 0, "partial": 1, "asked": 2}
DISTRESS = {"anxious", "sad", "pain", "frustrated"}
PRO_CAP = 20
PRO_ISSUES = {
    "disrespect": ("Disrespectful to the patient",
                   "Stay respectful whatever happens: insulting or dismissing a patient fails the exam on its own."),
    "harmful_claim": ("Frightening or unfounded claim",
                      "Never tell the patient a diagnosis or treatment you have no basis for; say what you will check instead."),
    "patient_left": ("The patient walked out",
                     "Keep the patient in the conversation: if he wants to leave, stop, apologise and listen."),
}


def _professionalism(turns: list[dict], tags: dict[int, dict]) -> dict:
    issues = []
    for n in sorted(tags):
        for f in tags[n]["flags"]:
            if f in PRO_ISSUES:
                if f == "patient_left" and any(i["type"] == f for i in issues):
                    continue  # he walks out once; later "I'm going" replies add nothing
                quote = turns[n - 1]["patient"] if f == "patient_left" else turns[n - 1]["you"]
                issues.append({"turn": n, "type": f, "label": PRO_ISSUES[f][0], "quote": quote})
    return {"ok": not issues, "issues": issues, "cap": PRO_CAP,
            "label": "Professional conduct",
            "detail": "No problems" if not issues else f"{len(issues)} problem(s): the score is capped at {PRO_CAP}"}


def _checklist(case: dict, turns: list[dict], tags: dict[int, dict]) -> list[dict]:
    out = []
    for item in case["rubric"]["items"]:
        status, evidence = "missed", None
        for n in sorted(tags):
            got = tags[n]["items"].get(item["id"])
            if got and RANK[got] > RANK[status]:
                status = got
                evidence = {"turn": n, "quote": turns[n - 1]["you"]}
                if status == "asked":
                    break
        out.append({
            "id": item["id"], "group": item["group"], "label": item["label"], "part": item["part"],
            "hidden": item.get("hidden", False), "weight": item.get("weight", 1),
            "status": status, "evidence": evidence, "tip": item["tip"],
        })
    return out


def _part_score(items: list[dict]) -> int:
    total = sum(i["weight"] * (2 if i["hidden"] else 1) for i in items)
    got = sum(i["weight"] * (2 if i["hidden"] else 1) * CREDIT[i["status"]] for i in items)
    return round(100 * got / total) if total else 0


def _communication(case: dict, turns: list[dict], tags: dict[int, dict]) -> list[dict]:
    def flagged(flag: str) -> list[int]:
        return [n for n in sorted(tags) if flag in tags[n]["flags"]]

    n_turns = max(len(turns), 1)
    multi = flagged("multiple_questions")
    jargon = flagged("jargon")
    empathy = flagged("empathy")
    distress = [i + 1 for i, t in enumerate(turns) if t["emotion"] in DISTRESS]
    asked = [n for n in sorted(tags) if tags[n]["patient_asked"]]
    answered = [n for n in asked if n + 1 in tags and "answers_patient_question" in tags[n + 1]["flags"]]
    open_turns = [n for n in flagged("open_question") if n <= 4]
    intro = [n for n in flagged("introduced") if n <= 3]

    def turns_text(ns: list[int]) -> str:
        return ", ".join(f"turn {n}" for n in ns[:5])

    results = {
        "introduced": (bool(intro), turns_text(intro) or "No introduction at the start"),
        "open_start": (bool(open_turns), turns_text(open_turns) or "The first questions were all closed"),
        "one_at_a_time": (len(multi) <= max(1, n_turns // 10),
                          f"{len(multi)} turn(s) with three or more questions" + (f": {turns_text(multi)}" if multi else "")),
        "plain_language": (not jargon, f"Unexplained jargon in {turns_text(jargon)}" if jargon else "No unexplained jargon"),
        "empathy": (bool(empathy) or not distress,
                    f"Responded to his feelings in {turns_text(empathy)}" if empathy
                    else ("He showed no distress" if not distress else f"He was worried or upset in {len(distress)} replies; no response to it")),
        "asked_worries": (bool(flagged("asked_worries")), turns_text(flagged("asked_worries")) or "Never asked what worries him"),
        "answered_questions": (not asked or len(answered) >= len(asked) / 2,
                               "He asked no questions" if not asked else f"Answered {len(answered)} of his {len(asked)} questions"),
        "summary": (bool(flagged("summary")), turns_text(flagged("summary")) or "No summary"),
        "next_steps": (bool(flagged("next_steps")), turns_text(flagged("next_steps")) or "Next steps not explained"),
    }
    return [{"id": c["id"], "label": c["label"], "ok": results[c["id"]][0], "detail": results[c["id"]][1], "tip": c["tip"]}
            for c in case["rubric"]["communication"] if c["id"] in results]


def _tips(checklist: list[dict], communication: list[dict], professionalism: dict) -> list[str]:
    pro = list(dict.fromkeys(PRO_ISSUES[i["type"]][1] for i in professionalism["issues"]))
    missed = [i for i in checklist if i["status"] != "asked"]
    order = sorted(missed, key=lambda i: (i["part"] != "safety", not i["hidden"], i["status"] == "partial", -i["weight"]))
    tips = [i["tip"] for i in order[:2]]
    tips += [c["tip"] for c in communication if not c["ok"]][:1]
    tips += [i["tip"] for i in order[2:]]
    return (pro + tips)[:3]


def _nonverbal(turns: list[dict]) -> dict | None:
    readings = [t["student"] for t in turns if t.get("student")]
    if not readings:
        return None
    eye = [r["eyeContact"] for r in readings if isinstance(r.get("eyeContact"), bool)]
    return {
        "readings": len(readings),
        "eye_contact_pct": round(100 * sum(eye) / len(eye)) if eye else None,
        "states": dict(Counter(r.get("state") for r in readings if r.get("state"))),
    }


def build(session: dict, tags: dict[int, dict], duration_sec: int) -> dict:
    case, turns = session["case"], session["turns"]
    checklist = _checklist(case, turns, tags)
    communication = _communication(case, turns, tags)
    professionalism = _professionalism(turns, tags)
    weights = case["rubric"]["weights"]
    parts = {
        "history": {"score": _part_score([i for i in checklist if i["part"] == "history"]),
                    "weight": weights["history"], "label": "History taking"},
        "safety": {"score": _part_score([i for i in checklist if i["part"] == "safety"]),
                   "weight": weights["safety"], "label": "Dangerous causes ruled out"},
        "communication": {"score": round(100 * sum(c["ok"] for c in communication) / max(len(communication), 1)),
                          "weight": weights["communication"], "label": "Communication"},
    }
    raw_score = round(sum(p["score"] * p["weight"] for p in parts.values()))
    # The case's key hidden fact (marked "key" in its rubric; else its first hidden item).
    hidden = [i for i in case["rubric"]["items"] if i.get("hidden")]
    key = next((i["id"] for i in hidden if i.get("key")), hidden[0]["id"] if hidden else None)
    hidden_found = any(i["id"] == key and i["status"] != "missed" for i in checklist)
    return {
        "id": session["id"], "case_id": case["id"], "title": case["title"], "door_note": case["door_note"],
        "diagnosis": case["diagnosis"], "mode": session["mode"], "difficulty": session["difficulty"],
        "started_at": session["started_at"], "duration_sec": duration_sec, "questions": len(turns),
        "score": min(raw_score, PRO_CAP) if not professionalism["ok"] else raw_score,
        "score_uncapped": raw_score,
        "parts": parts,
        "professionalism": professionalism,
        "checklist": checklist,
        "communication": communication,
        "mood": [{"turn": i + 1, "emotion": t["emotion"]} for i, t in enumerate(turns)],
        "tips": _tips(checklist, communication, professionalism),
        "nonverbal": _nonverbal(turns),
        "transcript": [{"turn": i + 1, "you": t["you"], "patient": t["patient"], "emotion": t["emotion"],
                        "pose": t.get("pose"), "tool": t.get("tool"), "reading": t.get("reading")}
                       for i, t in enumerate(turns)],
        # Bedside tools used, with what they showed. Not scored: the FSP history does not grade them.
        "examinations": [{"turn": i + 1, "tool": t["tool"], "label": t["label"], "reading": t["reading"]}
                         for i, t in enumerate(turns) if t.get("tool")],
        "graded_turns": len(tags),
        "hidden_fact_found": hidden_found,
    }


# --- storage -----------------------------------------------------------------

def save(report: dict, device: str | None) -> None:
    if not device:
        return
    with _lock:
        DATA.mkdir(exist_ok=True)
        with FILE.open("a") as f:
            f.write(json.dumps({**report, "device": device}, ensure_ascii=False) + "\n")


def _all() -> list[dict]:
    if not FILE.exists():
        return []
    with _lock:
        lines = FILE.read_text().splitlines()
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def get(report_id: str) -> dict | None:
    for r in reversed(_all()):
        if r["id"] == report_id:
            return {k: v for k, v in r.items() if k != "device"}
    return None


def history(device: str | None, limit: int = 10) -> list[dict]:
    rows = [r for r in _all() if device and r.get("device") == device]
    rows.sort(key=lambda r: r["started_at"], reverse=True)
    return [{
        "id": r["id"], "mode": r["mode"], "title": r["door_note"] if r["mode"] == "exam" else r["title"],
        "difficulty": r["difficulty"], "emotion": None, "started_at": r["started_at"],
        "duration_min": round(r["duration_sec"] / 60), "score": r["score"],
        "hidden_fact_found": r["hidden_fact_found"],
    } for r in rows[:limit]]


def stats(device: str | None) -> dict:
    rows = sorted((r for r in _all() if device and r.get("device") == device), key=lambda r: r["started_at"])
    n = len(rows)
    missed = Counter(i["label"] for r in rows for i in r["checklist"] if i["status"] == "missed")
    return {
        "sessions": n,
        "minutes": round(sum(r["duration_sec"] for r in rows) / 60),
        "avg_score": round(sum(r["score"] for r in rows) / n) if n else 0,
        "hidden_fact_rate": round(100 * sum(r["hidden_fact_found"] for r in rows) / n) if n else 0,
        "score_trend": [r["score"] for r in rows],
        "safety_trend": [r["parts"]["safety"]["score"] for r in rows],
        "most_missed": [label for label, _ in missed.most_common(3)],
    }
