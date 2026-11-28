"""Speech to text with Whisper, fully local.

Two engines, picked by platform:
- macOS (Apple Silicon): mlx-whisper with large-v3-turbo, ~0.3 s per question.
- Linux server (CPU only): faster-whisper with base.en (int8), ~0.8 s per question on
  giesing's 4 cores. large-v3-turbo takes ~11 s there and small.en ~2 s.
Override with WHISPER_ENGINE (mlx | faster) and WHISPER_MODEL.

The browser sends one recorded utterance (webm/opus); ffmpeg decodes it.

Whisper invents text when it hears silence or noise ("It's a long time. It's a long time...").
Two guards against that:
1. Energy check: audio with no stretch loud enough to be speech is never sent to Whisper.
2. Segment filter: segments Whisper itself marks as probably-not-speech, low-confidence or
   repetitive are dropped.
"""

import os
import subprocess
import sys
import threading
import time

import numpy as np

SAMPLE_RATE = 16000
ENGINE = os.environ.get("WHISPER_ENGINE") or ("mlx" if sys.platform == "darwin" else "faster")
MODEL = os.environ.get("WHISPER_MODEL") or (
    "mlx-community/whisper-large-v3-turbo" if ENGINE == "mlx" else "base.en"
)
_lock = threading.Lock()  # one transcription at a time
_model = None  # faster-whisper model, loaded on first use

FRAME = SAMPLE_RATE // 50  # 20 ms
SPEECH_RMS = 0.01  # frame level that counts as voice
MIN_SPEECH_S = 0.15  # at least this much voiced audio

# Thresholds as in OpenAI's Whisper (no-speech / log-prob / compression ratio).
NO_SPEECH_PROB = 0.6
MIN_AVG_LOGPROB = -1.0
MAX_COMPRESSION = 2.4

# Phrases Whisper typically invents from noise. Kept only when Whisper is confident
# (a real "Thank you." scored -0.22, the same words from noise -0.5).
_STOCK = {"thank you", "thanks", "thank you very much", "thanks for watching", "you", "bye", "okay", "ok"}
STOCK_MIN_LOGPROB = -0.35


def load_audio(data: bytes) -> np.ndarray:
    """Decode any container ffmpeg understands to 16 kHz mono float32."""
    out = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
        input=data, capture_output=True, check=True,
    ).stdout
    return np.frombuffer(out, np.int16).astype(np.float32) / 32768.0


def _segments(samples: np.ndarray) -> list[dict]:
    """Run Whisper and return segments as dicts (text, avg_logprob, no_speech_prob, compression_ratio)."""
    global _model
    if ENGINE == "mlx":
        import mlx_whisper

        out = mlx_whisper.transcribe(
            samples, path_or_hf_repo=MODEL, language="en", condition_on_previous_text=False,
            # No initial_prompt: on noise Whisper just repeats the prompt back as the transcript.
        )
        return out.get("segments", [])
    from faster_whisper import WhisperModel

    if _model is None:
        _model = WhisperModel(MODEL, device="cpu", compute_type="int8")
    segs, _ = _model.transcribe(
        samples, language="en", beam_size=1, condition_on_previous_text=False, without_timestamps=True
    )
    return [
        {"text": s.text, "avg_logprob": s.avg_logprob, "no_speech_prob": s.no_speech_prob,
         "compression_ratio": s.compression_ratio}
        for s in segs
    ]


def warm_up() -> None:
    """Load the model once so the first real question is fast."""
    with _lock:
        _segments(np.zeros(SAMPLE_RATE, dtype=np.float32))


def has_speech(audio: np.ndarray) -> bool:
    n = len(audio) // FRAME
    if n == 0:
        return False
    frames = audio[: n * FRAME].reshape(n, FRAME)
    rms = np.sqrt((frames**2).mean(axis=1))
    return (rms > SPEECH_RMS).sum() * FRAME / SAMPLE_RATE >= MIN_SPEECH_S


def _keep(seg: dict) -> bool:
    if seg.get("no_speech_prob", 0) > NO_SPEECH_PROB and seg.get("avg_logprob", 0) < MIN_AVG_LOGPROB:
        return False
    if seg.get("compression_ratio", 0) > MAX_COMPRESSION:  # "a long time. a long time. ..."
        return False
    if seg["text"].strip().strip(".!?,").lower() in _STOCK and seg.get("avg_logprob", 0) < STOCK_MIN_LOGPROB:
        return False
    return seg.get("avg_logprob", 0) >= MIN_AVG_LOGPROB - 0.3


def transcribe(audio: bytes) -> tuple[str, int]:
    """Return (text, milliseconds). Empty text means: no speech heard."""
    t0 = time.perf_counter()
    samples = load_audio(audio)
    if not has_speech(samples):
        return "", round((time.perf_counter() - t0) * 1000)
    with _lock:
        segs = _segments(samples)
    text = " ".join(s["text"].strip() for s in segs if _keep(s)).strip()
    return text, round((time.perf_counter() - t0) * 1000)
