"""Streaming TTS behind one interface. Voxtral TTS 3 (Mistral) is primary.

Every backend yields float32 mono PCM chunks at `SAMPLE_RATE` as soon as they arrive.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import AsyncIterator, Protocol

import httpx
import numpy as np

SAMPLE_RATE = 24000
log = logging.getLogger("tts")


class TTS(Protocol):
    def stream(self, text: str, voice: str, emotion: str | None) -> AsyncIterator[np.ndarray]: ...


class VoxtralTTS:
    """POST /v1/audio/speech, stream=true, response_format=pcm -> SSE of base64 f32le 24 kHz mono."""

    URL = "https://api.mistral.ai/v1/audio/speech"

    def __init__(self, api_key: str | None = None, model: str = "voxtral-mini-tts-3-0", expressiveness: float | None = None):
        self.key = api_key or os.environ["MISTRAL_API_KEY"]
        self.model, self.expressiveness = model, expressiveness
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), http2=False)

    SHORT = 45  # chars; below this, tagged requests often get HTTP 500 (not 429: no rate limit; see stream())

    def _body(self, voice: str, inp: str) -> dict:
        body = {"model": self.model, "voice_id": voice, "response_format": "pcm", "stream": True, "input": inp}
        if self.expressiveness:
            body["expressiveness"] = self.expressiveness
        return body

    async def _open(self, voice: str, inp: str) -> httpx.Response:
        req = self.client.build_request("POST", self.URL, json=self._body(voice, inp),
                                        headers={"Authorization": f"Bearer {self.key}", "Accept": "text/event-stream"})
        return await self.client.send(req, stream=True)

    @staticmethod
    def _discard(t: asyncio.Task):
        """Close the losing response of a race, whether it was cancelled, failed or completed."""
        if t.cancelled() or t.exception() is not None:
            return
        asyncio.ensure_future(t.result().aclose())

    @staticmethod
    async def _pcm(r: httpx.Response) -> AsyncIterator[np.ndarray]:
        try:
            async for line in r.aiter_lines():
                if line.startswith("data:"):
                    d = json.loads(line[5:])
                    if d.get("type") == "speech.audio.delta":
                        yield np.frombuffer(base64.b64decode(d["audio_data"]), dtype="<f4")
        finally:
            await r.aclose()

    async def stream(self, text: str, voice: str, emotion: str | None) -> AsyncIterator[np.ndarray]:
        """Measured 2026-11-28: lines under ~40 chars *with* an emotion tag (e.g. anxious) get HTTP 500
        most of the time; untagged lines and longer tagged lines always succeed. For short tagged lines we
        race tagged vs untagged and use the tagged one if it comes back 200 (failures return in 0.2-0.5 s),
        so no latency is added. Longer lines: tagged, one retry, then untagged. Retries happen only before
        any audio was produced, so nothing is duplicated. Voxtral still infers emotion from untagged text."""
        tagged = f"[emotion={emotion}]{text}" if emotion else None
        if tagged and len(text) < self.SHORT:
            t_tag = asyncio.create_task(self._open(voice, tagged))
            t_plain = asyncio.create_task(self._open(voice, text))
            r = await t_tag
            if r.status_code == 200:
                t_plain.add_done_callback(self._discard)
                t_plain.cancel()
            else:
                await r.aclose()
                log.info("voxtral %s on short tagged line, using untagged", r.status_code)
                r = await t_plain
            if r.status_code != 200:
                raise RuntimeError(f"voxtral {r.status_code}: {(await r.aread())[:300]!r}")
            async for pcm in self._pcm(r):
                yield pcm
            return

        inputs = [tagged, tagged, text] if tagged else [text, text]
        for attempt, inp in enumerate(inputs):
            r = await self._open(voice, inp)
            if r.status_code >= 500 and attempt < len(inputs) - 1:
                await r.aclose()
                log.info("voxtral %s on attempt %d, retrying", r.status_code, attempt + 1)
                await asyncio.sleep(0.15)
                continue
            if r.status_code != 200:
                body = await r.aread()
                await r.aclose()
                raise RuntimeError(f"voxtral {r.status_code}: {body[:300]!r}")
            async for pcm in self._pcm(r):
                yield pcm
            return
