"""Case creator, end to end through the real API: Opus drafts a case from a short form, it is
saved, a short exam is played with it and graded, and the self-test runs.

    cd backend && uv run python eval/run_case_creator_eval.py [--diagnosis "Acute appendicitis"] [--photo face.jpg]

Writes the case to a scratch folder (not data/cases) and the report to a scratch file. With
--photo it also creates the avatar on the media server (MEDIA_URL), which leaves a patient there.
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

import cases_api  # noqa: E402
import main  # noqa: E402
import persona  # noqa: E402
import reports  # noqa: E402


async def poll(client, url: str, every: float = 5, limit: float = 600) -> dict:
    t0 = time.monotonic()
    while True:
        r = (await client.get(url)).json()
        if r["status"] != "running" or time.monotonic() - t0 > limit:
            return r
        await asyncio.sleep(every)


async def run(args) -> int:
    tmp = Path(tempfile.mkdtemp())
    persona.CUSTOM_CASES = cases_api.CUSTOM = tmp / "cases"
    reports.FILE = tmp / "reports.jsonl"
    device, fails = "case-creator-eval", []
    form = {"diagnosis": args.diagnosis, "age": 24, "sex": "female", "personality": args.personality,
            "hidden_fact": args.hidden, "device": device}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t", timeout=600) as c:
        t0 = time.perf_counter()
        job = (await c.post("/api/cases/draft", json=form)).json()["job"]
        d = await poll(c, f"/api/cases/draft/{job}")
        print(f"draft: {d['status']} in {time.perf_counter() - t0:.0f} s")
        if d["status"] != "done":
            print("  error:", d.get("error"))
            return 1
        case = d["case"]
        print(f"  {case['title']} | {case['door_note']} | {case['diagnosis']}")
        print(f"  checklist: {len(case['rubric']['items'])} items, "
              f"{sum(i['part'] == 'safety' for i in case['rubric']['items'])} safety, "
              f"hidden: {[i['id'] for i in case['rubric']['items'] if i.get('hidden')]}")
        print(f"  warnings: {d['warnings']}")
        (tmp / "draft.json").write_text(json.dumps(case, indent=2, ensure_ascii=False))

        r = await c.post("/api/cases", json={"case": case, "device": device})
        if r.status_code != 200:
            print("save failed:", r.text)
            return 1
        cid = r.json()["id"]
        listed = (await c.get("/api/cases", params={"device": device})).json()
        if not any(x["id"] == cid and not x["builtin"] for x in listed):
            fails.append("saved case not listed for its device")
        if any(not x["builtin"] for x in (await c.get("/api/cases", params={"device": "someone-else"})).json()):
            fails.append("another device sees this case")

        if args.photo:
            r = await c.put(f"/api/cases/{cid}/photo", content=Path(args.photo).read_bytes())
            print("photo:", r.status_code, r.text[:200])
            if r.status_code != 200:
                fails.append(f"photo upload failed: {r.status_code}")

        s = (await c.post("/api/sessions", json={"mode": "practice", "difficulty": "medium", "case_id": cid,
                                                  "device": device})).json()
        print(f"session: {s.get('title')} avatar={s.get('avatar')}")
        for q in ["Hello, I'm Dr. Klein. What brings you here today?", "Since when exactly?",
                  "Do you take any medication?", "Are there any illnesses in your family?",
                  "What are you most worried about?"]:
            r = (await c.post(f"/api/sessions/{s['id']}/turn", json={"text": q})).json()
            print(f"  D: {q}\n  P: [{r['emotion']}{'|' + r['pose'] if r.get('pose') else ''}] {r['reply']}")
        rep = (await c.post(f"/api/sessions/{s['id']}/end")).json()
        print(f"report: score {rep['score']}, graded {rep['graded_turns']}/{rep['questions']}, "
              f"hidden found {rep['hidden_fact_found']}, tips {rep['tips'][:2]}")
        if rep["graded_turns"] < rep["questions"]:
            fails.append("not every turn was graded")

        job = (await c.post(f"/api/cases/{cid}/selftest", json={"difficulty": "medium"})).json()["job"]
        t = await poll(c, f"/api/cases/selftest/{job}")
        res = t.get("result") or {}
        print(f"selftest: {t['status']} in {t['elapsed_sec']} s, median {res.get('median_ms')} ms")
        for f in res.get("fails", []):
            print("  fail:", f)
        for p in res.get("judge_problems", []):
            print(f"  judge Q{p.get('turn')} {p.get('type')}: {p.get('why')}")
        if t["status"] != "done":
            fails.append(f"selftest {t['status']}: {t.get('error')}")

        r = await c.delete(f"/api/cases/{cid}", params={"device": "someone-else"})
        if r.status_code != 403:
            fails.append("another device could delete the case")
    print(f"\nfiles in {tmp}")
    print("RESULT:", "PASS" if not fails else "FAIL")
    for f in fails:
        print("  -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--diagnosis", default="Acute appendicitis")
    ap.add_argument("--personality", default="chatty law student, jokes when nervous, hates hospitals")
    ap.add_argument("--hidden", default="is secretly afraid she might be pregnant")
    ap.add_argument("--photo")
    sys.exit(asyncio.run(run(ap.parse_args())))
