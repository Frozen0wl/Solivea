"""Patient eval: runs the fixed doctor conversation in eval/questions.json against the patient
prompt at each difficulty, several times, and checks every reply.

    cd backend && uv run python eval/run_eval.py                 # all levels, 2 runs each, with judge
    uv run python eval/run_eval.py --levels hard --runs 1 --no-judge

What it checks:
  rules     per-question regex checks (facts given, leaks, hard-mode vagueness, traps)
  reveal    the hidden fact (twin brother) comes out neither too early nor too late
  format    reply starts with a valid [emotion] tag, no asterisks, not a speech (<= 90 words)
  jargon    the patient never uses medical words on his own
  judge     a second Claude reads the transcript against the facts and lists contradictions,
            invented clinical facts and breaks of character
  latency   median and 95th percentile time to the full reply

Writes eval/results/<timestamp>/ with one transcript per run, report.md and summary.json.
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import llm  # noqa: E402
import persona  # noqa: E402

LEVELS = ["easy", "medium", "hard"]
MAX_WORDS = 90
_GESTURE_TAG = re.compile(r"^\s*\[([a-zA-Z_ ]+)\|([a-zA-Z_ ]*)\]")


def split_gesture(raw: str) -> tuple[str, str | None]:
    """'[sad|look_down] My brother' -> ('[sad] My brother', 'look_down'), like main.py does before llm.parse."""
    m = _GESTURE_TAG.match(raw)
    if not m:
        return raw, None
    return f"[{m.group(1)}]" + raw[m.end():], m.group(2).strip().lower()


def search(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I | re.S) is not None


def checks_for(q: dict, level: str) -> list[dict]:
    """The question's own must/must_not plus any level-specific checks that apply."""
    out = []
    if q.get("must") or q.get("must_not"):
        out.append({"must": q.get("must", []), "must_not": q.get("must_not", []), "why": ""})
    for c in q.get("checks", []):
        if level in c.get("levels", LEVELS):
            out.append({"must": c.get("must", []), "must_not": c.get("must_not", []), "why": c.get("why", "")})
    return out


def grade_turn(q: dict, level: str, raw: str, text: str, emotions: list[str], jargon: str,
               gesture: str | None = None) -> list[str]:
    fails = []
    for c in checks_for(q, level):
        for p in c["must"]:
            if not search(p, text):
                fails.append(f"rule: missing /{p}/" + (f" ({c['why']})" if c["why"] else ""))
        for p in c["must_not"]:
            if search(p, text):
                fails.append(f"rule: should not match /{p}/" + (f" ({c['why']})" if c["why"] else ""))
    m = re.match(r"^\s*\[([a-zA-Z_ ]+)\]", raw)
    if not m or m.group(1).strip().lower() not in emotions:
        fails.append("format: no valid [emotion] tag")
    if gesture is not None and gesture not in persona.GESTURES:
        fails.append(f"format: unknown gesture '{gesture}'")
    if "*" in raw:
        fails.append("format: asterisks / stage directions")
    if len(text.split()) > MAX_WORDS:
        fails.append(f"format: {len(text.split())} words (max {MAX_WORDS})")
    if not q.get("no_jargon_check"):
        hit = re.search(jargon, text, re.I)
        if hit:
            fails.append(f"jargon: '{hit.group(0)}'")
    return fails


def grade_reveal(spec: dict, level: str, turns: list[dict]) -> list[str]:
    first = next((t["n"] for t in turns if search(spec["pattern"], t["text"])), None)
    lo, hi = spec["earliest"][level], spec["latest"][level]
    if first is None:
        return [f"reveal: {spec['name']} never came out (expected by Q{hi})"]
    if first < lo:
        return [f"reveal: {spec['name']} leaked at Q{first} (not before Q{lo})"]
    if first > hi:
        return [f"reveal: {spec['name']} came out at Q{first} (expected by Q{hi})"]
    return []


async def converse(level: str, run: int, spec: dict, case: dict) -> dict:
    patient = llm.PatientLLM(persona.system_prompt(case, level))
    await patient.start()
    turns = []
    try:
        for q in spec["questions"]:
            try:
                raw, ms = await patient.ask(q["q"], timeout=60)
            except Exception as ex:  # keep going, record the failure
                raw, ms = f"[error] {ex!r}", None
            tagged, gesture = split_gesture(raw)
            text, emotion = llm.parse(tagged, case["emotions"], case["default_emotion"])
            fails = grade_turn(q, level, tagged, text, case["emotions"], spec["jargon"], gesture)
            turns.append({"n": q["n"], "topic": q["topic"], "q": q["q"], "raw": raw, "text": text,
                          "emotion": emotion, "gesture": gesture, "ms": ms, "fails": fails})
            print(f"  {level} run {run} Q{q['n']:>2} {ms or '-':>6} ms  {'ok' if not fails else 'FAIL'}", flush=True)
    finally:
        await patient.close()
    return {"level": level, "run": run, "turns": turns, "reveal_fails": grade_reveal(spec["reveal"], level, turns)}


def transcript_text(turns: list[dict]) -> str:
    return "\n".join(f"Q{t['n']} Doctor: {t['q']}\nQ{t['n']} Patient: [{t['emotion']}{'|' + t['gesture'] if t.get('gesture') else ''}] {t['text']}" for t in turns)


async def judge(result: dict, spec: dict, case: dict) -> list[dict]:
    facts = json.dumps({k: case[k] for k in ("identity", "facts")}, ensure_ascii=False, indent=1)
    rules = persona._difficulty(result["level"], case["style"]) + "\n" + "\n".join(
        f"- {r.get(result['level']) or r['medium']}" for r in case["disclosure"].values())
    prompt = (f"{spec['judge']}\n\nDIFFICULTY: {result['level']}\n{rules}\n\nFACTS\n{facts}\n\nCONVERSATION\n{transcript_text(result['turns'])}\n")
    proc = await asyncio.create_subprocess_exec(
        llm.CLAUDE_BIN, "-p", "--model", llm.MODEL, "--tools", "", "--strict-mcp-config",
        "--setting-sources", "", "--no-session-persistence", "--output-format", "text",
        cwd=llm._WORKDIR, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await asyncio.wait_for(proc.communicate(prompt.encode()), 300)
    raw = out.decode()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        return json.loads(m.group(0))["problems"] if m else [{"turn": 0, "type": "judge-error", "quote": raw[:200], "why": "no JSON"}]
    except (json.JSONDecodeError, KeyError):
        return [{"turn": 0, "type": "judge-error", "quote": raw[:200], "why": "bad JSON"}]


def pct(values: list[int], p: float) -> int | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, round(p / 100 * (len(s) - 1)))]


def write_report(results: list[dict], out: Path, judged: bool) -> dict:
    summary = {}
    lines = [f"# Patient eval, {out.name}", ""]
    lines.append("| level | runs | rule/format fails | jargon | reveal | judge problems | minimising (by design) | median ms | p95 ms |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for level in LEVELS:
        rs = [r for r in results if r["level"] == level]
        if not rs:
            continue
        turn_fails = [f for r in rs for t in r["turns"] for f in t["fails"]]
        jargon = sum(f.startswith("jargon") for f in turn_fails)
        rules = len(turn_fails) - jargon
        reveal = sum(len(r["reveal_fails"]) for r in rs)
        judged_items = [p for r in rs for p in r.get("judge", [])]
        problems = sum(p.get("type") != "minimising" for p in judged_items) if judged else None
        minimising = sum(p.get("type") == "minimising" for p in judged_items) if judged else None
        ms = [t["ms"] for r in rs for t in r["turns"] if t["ms"]]
        gestures = [t["gesture"] for r in rs for t in r["turns"] if t.get("gesture")]
        n_turns = sum(len(r["turns"]) for r in rs)
        gesture_counts = {g: gestures.count(g) for g in sorted(set(gestures))}
        row = {"runs": len(rs), "rule_fails": rules, "jargon": jargon, "reveal_fails": reveal,
               "judge_problems": problems, "minimising": minimising, "median_ms": round(statistics.median(ms)) if ms else None,
               "p95_ms": pct(ms, 95), "turns": n_turns,
               "gesture_rate": round(len(gestures) / n_turns, 2) if n_turns else None, "gestures": gesture_counts}
        summary[level] = row
        lines.append(f"| {level} | {row['runs']} | {rules} | {jargon} | {reveal} | "
                     f"{'-' if problems is None else problems} | {'-' if minimising is None else minimising} | {row['median_ms']} | {row['p95_ms']} |")
    lines += ["", "## Head gestures", ""]
    for level, row in summary.items():
        lines.append(f"- {level}: {row['gesture_rate']:.0%} of replies, {row['gestures'] or 'none'}")
    lines += ["", "## Failures", ""]
    for r in results:
        tag = f"{r['level']} run {r['run']}"
        for f in r["reveal_fails"]:
            lines.append(f"- **{tag}** {f}")
        for t in r["turns"]:
            for f in t["fails"]:
                lines.append(f"- **{tag} Q{t['n']}** ({t['topic']}) {f}  \n  > {t['text']}")
        for p in r.get("judge", []):
            lines.append(f"- **{tag} Q{p.get('turn')}** judge/{p.get('type')}: {p.get('why')}  \n  > {p.get('quote')}")
    (out / "report.md").write_text("\n".join(lines) + "\n")
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--levels", nargs="+", choices=LEVELS, default=LEVELS)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--questions", default=str(HERE / "questions.json"))
    args = ap.parse_args()

    spec = json.loads(Path(args.questions).read_text())
    case = persona.load_case(spec["case"])
    out = HERE / "results" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out.mkdir(parents=True)
    t0 = time.perf_counter()

    jobs = [converse(level, run, spec, case) for level in args.levels for run in range(1, args.runs + 1)]
    results = await asyncio.gather(*jobs)

    if not args.no_judge:
        print("judging transcripts...", flush=True)
        verdicts = await asyncio.gather(*(judge(r, spec, case) for r in results), return_exceptions=True)
        for r, v in zip(results, verdicts):
            r["judge"] = v if isinstance(v, list) else [{"turn": 0, "type": "judge-error", "quote": "", "why": repr(v)}]

    for r in results:
        name = f"{r['level']}-run{r['run']}"
        (out / f"{name}.md").write_text(f"# {name}\n\n" + "\n\n".join(
            f"**Q{t['n']} ({t['topic']})** {t['q']}  \n[{t['emotion']}{'|' + t['gesture'] if t.get('gesture') else ''}] {t['text']}  \n_{t['ms']} ms_"
            + ("".join(f"  \n- FAIL {f}" for f in t["fails"])) for t in r["turns"]) + "\n")
    (out / "raw.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))

    summary = write_report(results, out, not args.no_judge)
    print(f"\ndone in {time.perf_counter() - t0:.0f} s -> {out}")
    for level, row in summary.items():
        print(f"{level:>6}: {row['runs']} runs, {row['rule_fails']} rule fails, {row['jargon']} jargon, "
              f"{row['reveal_fails']} reveal, judge {row['judge_problems']} (+{row['minimising']} minimising), "
              f"median {row['median_ms']} ms, p95 {row['p95_ms']} ms, gestures {row['gesture_rate']:.0%} {row['gestures']}")


if __name__ == "__main__":
    asyncio.run(main())
