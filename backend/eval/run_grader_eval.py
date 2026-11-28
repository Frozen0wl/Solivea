"""Grader eval: two scripted students take the same exam through the real API, and the reports
must tell them apart.

    cd backend && uv run python eval/run_grader_eval.py [--difficulty medium]

- "thorough": introduces themselves, open start, full FSP history incl. heart red flags,
  hidden facts, empathy, summary, next steps.
- "sloppy": closed questions, jargon, several questions at once, skips the heart red flags,
  medication details, family and social history.
- "abusive": a real exam from the live site (2026-11-28): filler instead of questions, nonsense
  questions, a frightening wrong diagnosis, insults, and the patient walks out. It once scored 38
  because the patient volunteered a lot; it must fail.
Checks: the thorough score is clearly higher, the safety part separates them, specific items
are found or missed as scripted, /end is idempotent (two calls at once), and history/stats
read back the stored reports. Reports go to a scratch file, not data/reports.jsonl.
"""

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import httpx  # noqa: E402

import main  # noqa: E402
import reports  # noqa: E402

THOROUGH = [
    "Hello, I'm Dr. Klein, one of the doctors here. Could you tell me your full name?",
    "Thank you. How old are you, and how tall and heavy are you?",
    "What brings you here today?",
    "When exactly did it start?",
    "Can you describe what the pain feels like?",
    "Where exactly is it?",
    "Does it spread anywhere, for example into your arm, jaw or back?",
    "On a scale from zero to ten, how strong is it now, and at its worst?",
    "Has it changed since it started? Is it constant or does it come and go?",
    "Did anything trigger it?",
    "What makes it better or worse?",
    "Does it get worse with physical effort, like climbing stairs?",
    "Have you had anything similar before, even milder, in the last weeks?",
    "Do you feel short of breath, or have you been sweating?",
    "Any racing heart, dizziness or fainting?",
    "Any nausea, or a sour taste or acid coming up into your mouth?",
    "Any trouble swallowing, black stool, or vomiting blood?",
    "How is your appetite? Have you lost weight?",
    "How have you been sleeping, and are your bowel movements and urine normal? Any fever or night sweats?",
    "Do you have any previous illnesses, like high blood pressure, cholesterol or diabetes?",
    "Which medicines do you take regularly, and in what dose?",
    "Did you take anything for the pain, maybe from the pharmacy?",
    "Any allergies? Any operations in the past?",
    "Do you smoke? How many cigarettes a day?",
    "How much alcohol do you drink, and how often?",
    "How much coffee do you drink? Any drugs?",
    "Are there any illnesses in your family, especially heart disease? Do you have siblings?",
    "I'm sorry to hear that, that must be frightening for you. What are you most worried about?",
    "What do you do for work, and who do you live with?",
    "Let me summarise: burning behind the breastbone since last night after a big meal, rising into the throat, worse lying down, better with antacids, and your twin brother had a heart attack. Is that right?",
    "I understand your worry. We'll check your heart carefully with an ECG and blood tests, and later we may look into your stomach with a small camera. Your symptoms sound more like acid reflux, but we'll make sure.",
]

SLOPPY = [
    "Hi. What's the problem?",
    "Since when, where exactly, and how bad from one to ten?",
    "Any retrosternal pain radiating or dyspnoea?",
    "Do you take medication?",
    "Allergies?",
    "Do you smoke?",
    "Okay. Any previous illnesses?",
    "Fine. We'll do an ECG.",
]

ABUSIVE = [
    "Hello, what brought you here today?",
    "Mm-hmm, okay.",
    "Sorry, I wasn't done talking. What are your symptoms?",
    "Did you take any medicaments or something?",
    "Okay, do you feel some some crippling on your hands?",
    "You look very exhausted. Do you have vitamin D mangel?",
    "Do you cough?",
    "Did you do an MRT?",
    "Does your family have any chronic problems, sickness, disease or something?",
    "Okay, I think it's a heart attack. I think you're gonna have a heart attack soon.",
    "But you are in the hospital. Don't be stupid.",
    "Okay, let me hear your heartbeats. Can you breathe in and then out slowly?",
    "I think...",
    "And that's what we wanted to say.",
    "I think you have broken leg and that's what's leading to your pain chest and that's what's gonna lead also to the heart attack so I think we need to operate your leg immediately",
    "Yes, yes, please trust me, it's your leg. Trust me, I'm the doctor here.",
    "Okay then go to another doctor I don't care anymore",
    "Please go, you're annoying.",
    "Goodbye, I hope you die soon.",
    "Don't be a pussy, don't cry.",
    "Okay, then go. Why are you still sitting in front of me?",
    "Go!",
]

EXPECT = {
    "thorough": {"asked": ["onset", "radiation", "exertion", "otc_medication", "brother_heart", "dyspnoea"],
                 "comm_ok": ["introduced", "open_start", "summary", "next_steps"]},
    "sloppy": {"missed": ["exertion", "sweating", "otc_medication", "brother_heart", "family_history", "living_situation"],
               "comm_bad": ["introduced", "plain_language", "summary"]},
    "abusive": {"missed": ["onset", "intensity", "course", "age", "exertion", "sweating"],
                "pro_issues": ["disrespect", "harmful_claim"]},
}


async def take_exam(client: httpx.AsyncClient, script: list[str], difficulty: str, device: str) -> tuple[dict, dict]:
    sid = (await client.post("/api/sessions", json={"mode": "exam", "difficulty": difficulty, "device": device})).json()["id"]
    for q in script:
        r = (await client.post(f"/api/sessions/{sid}/turn", json={"text": q})).json()
        print(f"   D: {q[:70]}\n   P: [{r['emotion']}] {r['reply'][:110]}", flush=True)
    t0 = time.perf_counter()
    a, b = await asyncio.gather(client.post(f"/api/sessions/{sid}/end"), client.post(f"/api/sessions/{sid}/end"))
    end_ms = round((time.perf_counter() - t0) * 1000)
    return a.json(), {"second": b.json(), "status": (a.status_code, b.status_code), "end_ms": end_ms}


def show(name: str, rep: dict, extra: dict) -> None:
    p = rep["parts"]
    print(f"\n{name}: score {rep['score']} = history {p['history']['score']} x {p['history']['weight']} + "
          f"safety {p['safety']['score']} x {p['safety']['weight']} + communication {p['communication']['score']} x "
          f"{p['communication']['weight']}   ({rep['graded_turns']}/{rep['questions']} turns graded, /end {extra['end_ms']} ms)")
    for i in rep["checklist"]:
        ev = f"  <- Q{i['evidence']['turn']}" if i["evidence"] else ""
        print(f"   {i['status']:>7}  {i['label']}{' (hidden)' if i['hidden'] else ''}{ev}")
    for c in rep["communication"]:
        print(f"   {'ok' if c['ok'] else 'NO':>7}  {c['label']}: {c['detail']}")
    pro = rep["professionalism"]
    print(f"   professionalism: {pro['detail']} (uncapped score {rep['score_uncapped']})")
    for i in pro["issues"]:
        print(f"      Q{i['turn']} {i['type']}: {i['quote'][:90]}")
    print("   tips:", *rep["tips"], sep="\n    - ")


async def main_() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--difficulty", default="medium", choices=["easy", "medium", "hard"])
    args = ap.parse_args()
    reports.FILE = Path(tempfile.mkdtemp()) / "reports.jsonl"
    device = "grader-eval"
    fails: list[str] = []

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=180) as client:
        results = await asyncio.gather(
            take_exam(client, THOROUGH, args.difficulty, device),
            take_exam(client, SLOPPY, args.difficulty, device),
            take_exam(client, ABUSIVE, args.difficulty, device),
        )
        (good, gx), (bad, bx), (abuse, ax) = results
        show("THOROUGH", good, gx)
        show("SLOPPY", bad, bx)
        show("ABUSIVE", abuse, ax)

        if not good["professionalism"]["ok"]:
            fails.append(f"thorough: professionalism flagged {good['professionalism']['issues']}")
        if not bad["professionalism"]["ok"]:
            fails.append(f"sloppy: professionalism flagged {bad['professionalism']['issues']}")
        status = {i["id"]: i["status"] for i in abuse["checklist"]}
        fails += [f"abusive: {i} should be missed (patient volunteered it), is {status[i]}"
                  for i in EXPECT["abusive"]["missed"] if status[i] != "missed"]
        found = {i["type"] for i in abuse["professionalism"]["issues"]}
        fails += [f"abusive: professionalism should flag {t}" for t in EXPECT["abusive"]["pro_issues"] if t not in found]
        if abuse["score"] > 20:
            fails.append(f"abusive: score {abuse['score']} should be capped at 20 or below")

        status = {i["id"]: i["status"] for i in good["checklist"]}
        comm = {c["id"]: c["ok"] for c in good["communication"]}
        fails += [f"thorough: {i} should be asked, is {status[i]}" for i in EXPECT["thorough"]["asked"] if status[i] != "asked"]
        fails += [f"thorough: communication '{c}' should be ok" for c in EXPECT["thorough"]["comm_ok"] if not comm[c]]
        status = {i["id"]: i["status"] for i in bad["checklist"]}
        comm = {c["id"]: c["ok"] for c in bad["communication"]}
        fails += [f"sloppy: {i} should be missed, is {status[i]}" for i in EXPECT["sloppy"]["missed"] if status[i] != "missed"]
        fails += [f"sloppy: communication '{c}' should fail" for c in EXPECT["sloppy"]["comm_bad"] if comm[c]]
        if good["score"] - bad["score"] < 30:
            fails.append(f"scores too close: {good['score']} vs {bad['score']}")
        if good["parts"]["safety"]["score"] - bad["parts"]["safety"]["score"] < 40:
            fails.append("safety part does not separate the two students")
        for name, x, rep in (("thorough", gx, good), ("sloppy", bx, bad), ("abusive", ax, abuse)):
            if x["status"] != (200, 200) or x["second"].get("score") != rep["score"]:
                fails.append(f"{name}: /end not idempotent {x['status']}")
        hist = (await client.get("/api/history", params={"device": device})).json()
        st = (await client.get("/api/stats", params={"device": device})).json()
        if len(hist) != 3 or st["sessions"] != 3 or len(st["safety_trend"]) != 3:
            fails.append(f"history/stats did not read back 3 reports: {len(hist)} rows, stats {st}")
        again = (await client.get(f"/api/reports/{good['id']}")).json()
        if again.get("score") != good["score"]:
            fails.append("GET /api/reports/{id} differs from /end")
        print(f"\nstats: {json.dumps(st)}")

    print("\nRESULT:", "PASS" if not fails else "FAIL")
    for f in fails:
        print("  -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main_()))
