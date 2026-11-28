"""Speech to text with Whisper large-v3-turbo on Apple Silicon (mlx-whisper), fully local.

Uses the model already in the Hugging Face cache (mlx-community/whisper-large-v3-turbo).
The browser sends one recorded utterance (webm/opus); ffmpeg decodes it.
"""

import os
import tempfile
import threading
import time

import mlx_whisper
import numpy as np

MODEL = os.environ.get("WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
_lock = threading.Lock()  # one transcription at a time on the GPU


def warm_up() -> None:
    """Load the model once so the first real question is fast."""
    with _lock:
        mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=MODEL, language="en")


def transcribe(audio: bytes, suffix: str = ".webm") -> tuple[str, int]:
    """Return (text, milliseconds)."""
    t0 = time.perf_counter()
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(audio)
        f.flush()
        with _lock:
            out = mlx_whisper.transcribe(
                f.name,
                path_or_hf_repo=MODEL,
                language="en",
                condition_on_previous_text=False,
                # Medical context helps with terms like "breastbone" or "ibuprofen".
                initial_prompt="A doctor is taking a patient's medical history.",
            )
    return out["text"].strip(), round((time.perf_counter() - t0) * 1000)
