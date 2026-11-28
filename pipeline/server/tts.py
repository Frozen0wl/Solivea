"""Streaming TTS behind one interface: ElevenLabs (default when ELEVENLABS_API_KEY is set) and
Voxtral TTS 3 (Mistral, fallback). Every backend yields float32 mono PCM chunks at `SAMPLE_RATE`
as soon as they arrive.

A voice is a dict: {"provider": "elevenlabs" | "voxtral", "id": "<voice id>", "model"?: "<model>"}.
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


# ---------------------------------------------------------------------------------------------- ElevenLabs

# Patient emotion -> ElevenLabs v3 audio tag (performed, not read aloud; checked by transcribing the output).
EL_TAGS = {"anxious": "nervous", "sad": "sad", "pain": "pained", "frustrated": "frustrated",
           "relieved": "relieved", "embarrassed": "embarrassed"}
EL_MODELS = {
    "eleven_v3": "most expressive, follows emotion tags; first audio ~0.6-0.8 s",
    "eleven_flash_v2_5": "fastest (~0.35 s first audio); no tags, emotion only from the wording",
}


class ElevenLabsTTS:
    """POST /v1/text-to-speech/{voice}/stream?output_format=pcm_24000 -> raw s16le 24 kHz mono."""

    URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}/stream?output_format=pcm_24000"

    def __init__(self, api_key: str | None = None, model: str = "eleven_v3"):
        self.key = api_key or os.environ["ELEVENLABS_API_KEY"]
        self.model = model
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))
        self._voices: tuple[float, list] | None = None

    async def stream(self, text: str, voice: str, emotion: str | None, model: str | None = None,
                     emotion_name: str | None = None) -> AsyncIterator[np.ndarray]:
        model = model or self.model
        tag = EL_TAGS.get(emotion_name or "", emotion) if model == "eleven_v3" else None
        body = {"text": f"[{tag}] {text}" if tag else text, "model_id": model}
        url = self.URL.format(voice=voice)
        for attempt in range(2):  # one retry on a transient 5xx before any audio
            async with self.client.stream("POST", url, json=body, headers={"xi-api-key": self.key}) as r:
                if r.status_code >= 500 and attempt == 0:
                    await r.aread()
                    await asyncio.sleep(0.2)
                    continue
                if r.status_code != 200:
                    raise RuntimeError(f"elevenlabs {r.status_code}: {(await r.aread())[:300]!r}")
                rest = b""
                async for chunk in r.aiter_bytes():
                    data = rest + chunk
                    n = len(data) // 2 * 2
                    rest = data[n:]
                    if n:
                        yield np.frombuffer(data[:n], dtype="<i2").astype(np.float32) / 32768.0
                return

    async def voices(self) -> list[dict]:
        """The account's voices (cached 10 min)."""
        import time
        if self._voices and time.time() - self._voices[0] < 600:
            return self._voices[1]
        r = await self.client.get("https://api.elevenlabs.io/v2/voices?page_size=100", headers={"xi-api-key": self.key})
        r.raise_for_status()
        out = []
        for v in r.json().get("voices", []):
            lab = v.get("labels") or {}
            out.append({"provider": "elevenlabs", "id": v["voice_id"], "name": v["name"].split(" - ")[0],
                        "description": v["name"].split(" - ")[1] if " - " in v["name"] else "",
                        "gender": lab.get("gender"), "age": lab.get("age"), "accent": lab.get("accent"),
                        "preview_url": v.get("preview_url")})
        self._voices = (time.time(), out)
        return out

    async def lookup_library(self, voice_id: str) -> dict | None:
        """A voice from the public ElevenLabs voice library, by id (usable for TTS without adding it to the account)."""
        r = await self.client.get("https://api.elevenlabs.io/v1/shared-voices",
                                  params={"page_size": 5, "search": voice_id}, headers={"xi-api-key": self.key})
        r.raise_for_status()
        for v in r.json().get("voices", []):
            if v.get("voice_id") == voice_id:
                name = v.get("name", voice_id)
                return {"provider": "elevenlabs", "id": voice_id, "name": name.split(" - ")[0],
                        "description": name.split(" - ")[1] if " - " in name else (v.get("description") or "")[:60],
                        "gender": v.get("gender"), "age": v.get("age"), "accent": v.get("accent"), "library": True}
        return None

    async def quota(self) -> dict | None:
        try:
            r = await self.client.get("https://api.elevenlabs.io/v1/user/subscription", headers={"xi-api-key": self.key})
            d = r.json()
            return {"tier": d["tier"], "characters_used": d["character_count"], "characters_limit": d["character_limit"]}
        except Exception:  # noqa: BLE001 - key without user_read, or offline
            return None


# Voxtral preset voices (English) for the voice picker
VOXTRAL_VOICES = [
    {"provider": "voxtral", "id": "voice_485", "name": "Rob", "gender": "male", "accent": "american"},
    {"provider": "voxtral", "id": "voice_3150", "name": "James", "gender": "male", "accent": "american"},
    {"provider": "voxtral", "id": "voice_478", "name": "Sheila", "gender": "female", "accent": "american"},
    {"provider": "voxtral", "id": "voice_447", "name": "Margaret", "gender": "female", "accent": "american"},
    {"provider": "voxtral", "id": "voice_1788", "name": "David", "gender": "male", "accent": "british"},
    {"provider": "voxtral", "id": "voice_591", "name": "Fred", "gender": "male", "accent": "british"},
    {"provider": "voxtral", "id": "voice_3147", "name": "Howard", "gender": "male", "accent": "british"},
    {"provider": "voxtral", "id": "voice_1787", "name": "Mary", "gender": "female", "accent": "british"},
    {"provider": "voxtral", "id": "voice_590", "name": "Harriet", "gender": "female", "accent": "british"},
]


def voice_of(scenario: dict) -> dict:
    """The patient's voice. Scenarios may set "voice": {...}; older ones only have a Voxtral "voice_id"."""
    v = scenario.get("voice")
    if isinstance(v, dict) and v.get("id"):
        return {"provider": v.get("provider", "elevenlabs"), "id": v["id"], **({"model": v["model"]} if v.get("model") else {})}
    return {"provider": "voxtral", "id": scenario.get("voice_id", "voice_485")}
