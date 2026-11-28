"""Patient LLM: Claude (Opus by default, no extended thinking, for speed) through the Claude Code CLI, using the user's subscription.

One long-lived `claude -p` process per exam session, fed over stdin in stream-json mode.
That keeps the conversation history inside Claude and avoids paying the CLI start-up time
(~4 s) on every question; a turn then costs only the model time.

Settings (repo-root .env, all optional):
  PATIENT_MODEL   model alias or id for the patient (default: opus)
  CLAUDE_BIN      path to the claude CLI (default: claude on PATH)
"""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

MODEL = os.environ.get("PATIENT_MODEL", "opus")
CLAUDE_BIN = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
PROVIDER = "claude-cli"

# Run outside the repo so no CLAUDE.md, project settings or memory leak into the patient.
_WORKDIR = tempfile.mkdtemp(prefix="solivea-patient-")

_TAG = re.compile(r"^\s*\[([a-zA-Z_ ]+)\]\s*")
# A later tag, also in the gesture form '[sad|look_down]'; group 1 = line break before it.
_LATER_TAG = re.compile(r"(\n\s*)?\[[a-zA-Z_ ]+(?:\|[a-zA-Z_ ]+)?\]\s*")
# Single words between asterisks that are stage directions, not emphasis.
_ACTIONS = {"sighs", "sigh", "pauses", "pause", "laughs", "chuckles", "coughs", "winces", "nods", "shrugs",
            "groans", "smiles", "frowns", "swallows", "hesitates", "grimaces", "sniffs", "gulps", "exhales"}


def _log(msg: str) -> None:
    print(f"[llm] {msg}", file=sys.stderr, flush=True)


def parse(raw: str, allowed: list[str], default: str) -> tuple[str, str]:
    """'[sad] My brother...' -> ('My brother...', 'sad'). Drops stage directions and stray markup.

    Later tags are never spoken:
    - after a line break it is the same answer continuing ("...honest.\n\n[sad|look_down] At home...
      I live alone."), so only the tag is dropped;
    - glued into the text it is a second, duplicate answer ("...right.[embarrassed] About ten."),
      so everything from there is cut.
    *is* (emphasis) keeps the word; *sighs* or *rubs his chest* (stage directions) are dropped.
    """
    text = raw.strip()
    emotion = default
    m = _TAG.match(text)
    if m:
        tag = m.group(1).strip().lower()
        emotion = tag if tag in allowed else default
        text = text[m.end():]
    while (later := _LATER_TAG.search(text)):
        if later.group(1) is None:  # inline: a duplicate answer
            _log(f"cut a second answer: {text[later.start():][:80]!r}")
            text = text[: later.start()]
            break
        _log(f"kept a continuation, dropped its tag: {later.group(0).strip()!r}")
        text = text[: later.start()] + "\n\n" + text[later.end():]
    text = re.sub(r"\*(\w[\w'-]*)\*", lambda w: "" if w.group(1).lower() in _ACTIONS else w.group(1), text)
    text = re.sub(r"\*[^*]*\*", "", text)  # *rubs his chest*
    text = re.sub(r"\s+", " ", text).strip().strip('"')
    return text, emotion


class PatientLLM:
    """One Claude conversation playing the patient.

    A background task reads the CLI's event stream. A reply is handed back the moment the model's
    message ends (stream event `message_stop`), not at the CLI's final `result` event: after each
    turn the CLI spends another 1.5-4.5 s on its own bookkeeping (post-turn summary) before `result`.

    Guards against mixed-up replies (one eval turn came back as two answers glued together):
    - per turn only the first text block of the first assistant message counts; anything else is
      dropped and logged;
    - every reply carries its turn number (one `result` event closes each turn), and ask() only
      accepts the reply for its own question;
    - a question that times out restarts the CLI, with the conversation so far in the system
      prompt, so a late reply can never answer the next question.
    """

    def __init__(self, system_prompt: str, model: str | None = None):
        self.system_prompt = system_prompt
        self.model = model or MODEL  # the exam grader runs on a faster model than the patient
        self.proc: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task | None = None
        self.replies: asyncio.Queue = asyncio.Queue()
        self.lock = asyncio.Lock()
        self.sent = 0  # questions written to the current process
        self.history: list[tuple[str, str]] = []  # (doctor, raw patient reply), survives restarts

    def _prompt(self) -> str:
        if not self.history:
            return self.system_prompt
        lines = "\n".join(f"Doctor: {q}\nYou: {a}" for q, a in self.history)
        return (f"{self.system_prompt}\n\n# The conversation so far\n"
                f"Continue it naturally; do not repeat yourself.\n\n{lines}")

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            CLAUDE_BIN, "-p",
            "--model", self.model,
            "--system-prompt", self._prompt(),
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--include-partial-messages",
            "--verbose",
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--no-session-persistence",
            cwd=_WORKDIR,
            # No extended thinking: the patient should answer right away.
            env={**os.environ, "MAX_THINKING_TOKENS": "0"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=1 << 22,
        )
        self.sent = 0
        self.replies = asyncio.Queue()
        self.reader = asyncio.create_task(self._read_events(self.proc, self.replies))

    async def ask(self, text: str, timeout: float = 45) -> tuple[str, int]:
        """Send the doctor's line, return (raw patient reply, milliseconds)."""
        async with self.lock:
            if not self.proc or self.proc.returncode is not None:
                await self.start()
            t0 = time.perf_counter()
            turn = self.sent
            self.sent += 1
            msg = {"type": "user", "message": {"role": "user", "content": text}}
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            await self.proc.stdin.drain()
            deadline = t0 + timeout
            try:
                while True:
                    got, reply = await asyncio.wait_for(self.replies.get(), max(0.0, deadline - time.perf_counter()))
                    if got is not None and got < turn:
                        _log(f"dropped a late reply for turn {got}: {str(reply)[:80]!r}")
                        continue
                    break
            except asyncio.TimeoutError:
                _log(f"turn {turn} timed out after {timeout}s, restarting the CLI")
                await self._kill()
                raise
            if isinstance(reply, Exception):
                raise reply
            self.history.append((text, reply))
            return reply, round((time.perf_counter() - t0) * 1000)

    @staticmethod
    async def _read_events(proc: asyncio.subprocess.Process, replies: asyncio.Queue) -> None:
        turn = 0  # completed turns (one `result` event each)
        delivered = -1  # last turn a reply was handed out for
        blocks: dict[int, list[str]] = {}
        while True:
            line = await proc.stdout.readline()
            if not line:
                await replies.put((None, RuntimeError("claude CLI exited")))
                return
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = ev.get("type")
            if kind == "stream_event":
                e = ev.get("event", {})
                t = e.get("type")
                if t == "message_start":
                    blocks = {}
                elif t == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                    blocks.setdefault(e.get("index", 0), []).append(e["delta"]["text"])
                elif t == "message_stop":
                    texts = ["".join(blocks[i]) for i in sorted(blocks)]
                    texts = [x for x in texts if x.strip()]
                    if delivered >= turn:
                        _log(f"dropped an extra message in turn {turn}: {' | '.join(texts)[:120]!r}")
                    elif texts:
                        if len(texts) > 1:
                            _log(f"turn {turn} had {len(texts)} text blocks, kept the first: {texts[1:]!r}"[:200])
                        delivered = turn
                        await replies.put((turn, texts[0]))
            elif kind == "result":
                if delivered < turn:  # the turn ended without a usable reply
                    err = ev.get("result") if ev.get("is_error") else "empty reply"
                    await replies.put((turn, RuntimeError(f"claude error: {err}")))
                    delivered = turn
                turn += 1

    async def _kill(self) -> None:
        if self.reader:
            self.reader.cancel()
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()

    async def close(self) -> None:
        await self._kill()
