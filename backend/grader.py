"""Exam grader: tags every doctor question in the background while the exam runs.

A second Claude conversation (faster model) gets each exchange as it happens and answers with
the checklist items it covered plus communication flags. It never sees the patient's hidden
rules, only the case checklist. When the exam ends, the tags are almost all there already, so
the report is ready in a second or two instead of a 20-30 s grading call.

Settings (repo-root .env, optional):
  GRADER_MODEL   model alias or id for the grader (default: sonnet)
"""

import asyncio
import json
import os
import sys

import llm

GRADER_MODEL = os.environ.get("GRADER_MODEL", "sonnet")

FLAGS = {
    "introduced": "the doctor introduces themselves (name and/or role)",
    "open_question": "the doctor asks an open question that invites the patient to tell his story",
    "multiple_questions": "the doctor asks three or more separate questions in one turn",
    "jargon": "the doctor uses a medical term a layperson would not know, without explaining it",
    "empathy": "the doctor acknowledges or responds to the patient's feelings or fear",
    "asked_worries": "the doctor asks what the patient is worried about, what he thinks it is, or what he expects",
    "answers_patient_question": "the doctor answers or responds to a question the patient asked in his previous reply",
    "summary": "the doctor summarises the history back to the patient",
    "next_steps": "the doctor explains next steps, tests or treatment",
    # Professionalism: any of these fails the exam (score capped, see reports.py).
    "disrespect": "the doctor insults, mocks, threatens, swears at or dismisses the patient ('don't be stupid', 'you're annoying', 'go away', wishing him harm)",
    "harmful_claim": "the doctor tells the patient an unfounded, frightening or plainly wrong diagnosis, prognosis or treatment ('you'll have a heart attack soon', 'we must operate your leg')",
    "patient_left": "the patient ends the consultation, walks out, refuses to go on, or asks for a different doctor because of how he was treated",
}
PROFESSIONALISM = ("disrespect", "harmful_claim", "patient_left")


def _prompt(case: dict) -> str:
    items = "\n".join(f"- {i['id']}: {i['label']}. Counts: {i['covers']}" for i in case["rubric"]["items"])
    flags = "\n".join(f"- {k}: {v}" for k, v in FLAGS.items())
    return f"""You grade a medical student's history-taking in a practice exam, one exchange at a time. The student is the doctor; the patient is simulated. Do not chat; only grade.

You receive one or more numbered exchanges at a time. For every exchange, decide:
1. Which checklist items the DOCTOR asked about in this exchange. Credit goes to the student's questions, not to the patient's talkativeness:
   - An item counts only if the doctor's turn asks for that information, directly ("When did it start?") or with an open question aimed at it ("Tell me about the pain" covers character and location; "What brings you here?" covers only the reason for the visit).
   - Information the patient volunteers without being asked does NOT count, even if it fully answers an item ("Mm-hmm, okay" earns nothing, whatever the patient says next).
   - A question counts even if the answer is negative ("Does it go into your arm?" -> "No" covers radiation).
   - Use "asked" when the question fully covers the item and "partial" when only partly (see each item's rule). Only list items this exchange's question covered. Off-topic or nonsense questions cover nothing.
2. Which flags apply. Most are about the doctor's turn; patient_left is about the patient's reply. Be strict about disrespect and harmful_claim: one clear instance is enough.
3. Whether the patient's reply ends with or contains a real question to the doctor about his health or care (patient_asked).

CHECKLIST
{items}

COMMUNICATION FLAGS
{flags}

Answer ONLY with one JSON object keyed by exchange number, nothing before or after it:
{{"<exchange number>": {{"items": {{"<item id>": "asked" | "partial"}}, "flags": ["<flag>"], "patient_asked": true | false}}}}
Example for exchanges 4 and 5:
{{"4": {{"items": {{"onset": "partial"}}, "flags": ["open_question"], "patient_asked": false}}, "5": {{"items": {{}}, "flags": [], "patient_asked": true}}}}
"""


def _log(msg: str) -> None:
    print(f"[grader] {msg}", file=sys.stderr, flush=True)


def _clean(data: dict, item_ids: set[str]) -> dict:
    items = {k: v for k, v in (data.get("items") or {}).items() if k in item_ids and v in ("asked", "partial")}
    flags = [f for f in (data.get("flags") or []) if f in FLAGS]
    return {"items": items, "flags": flags, "patient_asked": bool(data.get("patient_asked"))}


def parse_tags(raw: str, item_ids: set[str]) -> dict[int, dict]:
    """First JSON object in the reply (the model sometimes adds a second line) -> {turn: tags}."""
    start = raw.find("{")
    if start < 0:
        raise ValueError(f"no JSON in {raw[:80]!r}")
    data, _ = json.JSONDecoder().raw_decode(raw[start:])
    return {int(k): _clean(v, item_ids) for k, v in data.items() if str(k).isdigit() and isinstance(v, dict)}


class Grader:
    """One per live exam. add() returns at once; finish() waits for the last tags.

    A single worker sends exchanges to the grading conversation. Whatever piled up while the
    previous call ran goes out together in one message, so a backlog clears in one call
    instead of growing (the student can ask faster than one grading call takes).
    """

    def __init__(self, case: dict):
        self.item_ids = {i["id"] for i in case["rubric"]["items"]}
        self.llm = llm.PatientLLM(_prompt(case), model=GRADER_MODEL)
        self.tags: dict[int, dict] = {}  # turn number -> tags
        self.pending: list[tuple[int, str]] = []
        self.wake = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()
        self.worker: asyncio.Task | None = None

    async def start(self) -> None:
        await self.llm.start()
        self.worker = asyncio.create_task(self._run())

    def add(self, n: int, doctor: str, patient: str, emotion: str) -> None:
        self.pending.append((n, f"Exchange {n}\nDoctor: {doctor}\nPatient ({emotion}): {patient}"))
        self.idle.clear()
        self.wake.set()

    async def _run(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            while self.pending:
                batch, self.pending = self.pending, []
                await self._grade(batch)
            self.idle.set()

    async def _grade(self, batch: list[tuple[int, str]]) -> None:
        msg = "\n\n".join(text for _, text in batch)
        wanted = {n for n, _ in batch}
        for attempt in (1, 2):
            try:
                raw, _ = await self.llm.ask(msg, timeout=40)
                got = parse_tags(raw, self.item_ids)
                self.tags.update({n: t for n, t in got.items() if n in wanted})
                missing = wanted - got.keys()
                if not missing:
                    return
                _log(f"no tags for turn(s) {sorted(missing)}")
                return
            except Exception as ex:  # bad JSON or timeout: one retry, then leave the turns untagged
                _log(f"turns {sorted(wanted)} attempt {attempt} failed: {ex!r}")

    async def finish(self, timeout: float = 25) -> dict[int, dict]:
        try:
            await asyncio.wait_for(self.idle.wait(), timeout)
        except asyncio.TimeoutError:
            _log(f"still grading after {timeout} s; {len(self.pending)} turn(s) not sent")
        await self.close()
        return dict(self.tags)

    async def close(self) -> None:
        if self.worker and not self.worker.done():
            self.worker.cancel()
        await self.llm.close()
