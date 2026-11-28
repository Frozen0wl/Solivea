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


def parse(raw: str, allowed: list[str], default: str) -> tuple[str, str]:
    """'[sad] My brother...' -> ('My brother...', 'sad'). Drops stage directions and stray markup."""
    text = raw.strip()
    emotion = default
    m = _TAG.match(text)
    if m:
        tag = m.group(1).strip().lower()
        emotion = tag if tag in allowed else default
        text = text[m.end():]
    text = re.sub(r"\*[^*]*\*", "", text)  # *sighs*
    text = re.sub(r"\s+", " ", text).strip().strip('"')
    return text, emotion


class PatientLLM:
    """One Claude conversation playing the patient.

    A background task reads the CLI's event stream. A reply is handed back the moment the model's
    message ends (stream event `message_stop`), not at the CLI's final `result` event: after each
    turn the CLI spends another 1.5-4.5 s on its own bookkeeping (post-turn summary) before `result`.
    The next question can be written meanwhile; the CLI queues it.
    """

    def __init__(self, system_prompt: str):
        self.system_prompt = system_prompt
        self.proc: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task | None = None
        self.replies: asyncio.Queue = asyncio.Queue()
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            CLAUDE_BIN, "-p",
            "--model", MODEL,
            "--system-prompt", self.system_prompt,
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
        self.replies = asyncio.Queue()
        self.reader = asyncio.create_task(self._read_events(self.proc, self.replies))

    async def ask(self, text: str, timeout: float = 45) -> tuple[str, int]:
        """Send the doctor's line, return (raw patient reply, milliseconds)."""
        async with self.lock:
            if not self.proc or self.proc.returncode is not None:
                await self.start()
            while not self.replies.empty():  # drop a late reply from a turn that timed out
                self.replies.get_nowait()
            t0 = time.perf_counter()
            msg = {"type": "user", "message": {"role": "user", "content": text}}
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            await self.proc.stdin.drain()
            reply = await asyncio.wait_for(self.replies.get(), timeout)
            if isinstance(reply, Exception):
                raise reply
            return reply, round((time.perf_counter() - t0) * 1000)

    @staticmethod
    async def _read_events(proc: asyncio.subprocess.Process, replies: asyncio.Queue) -> None:
        text: list[str] = []
        while True:
            line = await proc.stdout.readline()
            if not line:
                await replies.put(RuntimeError("claude CLI exited"))
                return
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = ev.get("type")
            if kind == "stream_event":
                e = ev.get("event", {})
                if e.get("type") == "message_start":
                    text = []
                elif e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                    text.append(e["delta"]["text"])
                elif e.get("type") == "message_stop":
                    await replies.put("".join(text))
            elif kind == "result" and ev.get("is_error"):
                await replies.put(RuntimeError(f"claude error: {ev.get('result')}"))

    async def close(self) -> None:
        if self.reader:
            self.reader.cancel()
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()
