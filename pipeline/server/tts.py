"""Streaming TTS behind one interface. Voxtral TTS 3 (Mistral) is primary.

Every backend yields float32 mono PCM chunks at `SAMPLE_RATE` as soon as they arrive.
"""
from __future__ import annotations

import base64
import json
import os
from typing import AsyncIterator, Protocol

import httpx
import numpy as np

SAMPLE_RATE = 24000


class TTS(Protocol):
    def stream(self, text: str, voice: str, emotion: str | None) -> AsyncIterator[np.ndarray]: ...


class VoxtralTTS:
    """POST /v1/audio/speech, stream=true, response_format=pcm -> SSE of base64 f32le 24 kHz mono."""

    URL = "https://api.mistral.ai/v1/audio/speech"

    def __init__(self, api_key: str | None = None, model: str = "voxtral-mini-tts-3-0", expressiveness: float | None = None):
        self.key = api_key or os.environ["MISTRAL_API_KEY"]
        self.model, self.expressiveness = model, expressiveness
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), http2=False)

    async def stream(self, text: str, voice: str, emotion: str | None) -> AsyncIterator[np.ndarray]:
        body = {"model": self.model, "voice_id": voice, "response_format": "pcm", "stream": True,
                "input": f"[emotion={emotion}]{text}" if emotion else text}
        if self.expressiveness:
            body["expressiveness"] = self.expressiveness
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "text/event-stream"}
        async with self.client.stream("POST", self.URL, json=body, headers=headers) as r:
            if r.status_code != 200:
                raise RuntimeError(f"voxtral {r.status_code}: {(await r.aread())[:300]!r}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                d = json.loads(line[5:])
                if d.get("type") == "speech.audio.delta":
                    yield np.frombuffer(base64.b64decode(d["audio_data"]), dtype="<f4")
