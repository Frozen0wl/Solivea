"""Facial expression recognition for the student webcam: EmotiEffLib enet_b0_8_best_afew
(EfficientNet-B0 trained on AffectNet, Apache-2.0, https://github.com/sb-ai-lab/EmotiEffLib).

The browser finds the face (MediaPipe), crops it and posts a small JPEG; this returns the 8 class
probabilities. The model (16 MB) is downloaded on first use from a pinned commit and checked by SHA-256.
~10-20 ms per crop on a laptop CPU.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import urllib.request
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("fer")

CLASSES = ["anger", "contempt", "disgust", "fear", "happiness", "neutral", "sadness", "surprise"]
_COMMIT = "8de2d590c5d6174cd6c381848db64da54daff46f"
_URL = (f"https://raw.githubusercontent.com/sb-ai-lab/EmotiEffLib/{_COMMIT}"
        "/models/affectnet_emotions/onnx/enet_b0_8_best_afew.onnx")
_SHA256 = "7aa2ea31c1311f4f8aa9d3fdb085d418dd4e7a48c4b9ed41df8c044f91d0213f"
MODEL = Path(__file__).resolve().parent.parent / "assets" / "models" / "enet_b0_8_best_afew.onnx"
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


class FER:
    def __init__(self, model: Path = MODEL):
        self.model = model
        self._sess = None
        self._lock = threading.Lock()

    def _ensure(self):
        if self._sess is not None:
            return
        with self._lock:
            if self._sess is not None:
                return
            if not self.model.exists():
                self.model.parent.mkdir(parents=True, exist_ok=True)
                log.info("downloading FER model (16 MB) ...")
                tmp = self.model.with_suffix(".part")
                urllib.request.urlretrieve(_URL, tmp)
                digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
                if digest != _SHA256:
                    tmp.unlink()
                    raise RuntimeError(f"FER model checksum mismatch ({digest})")
                tmp.rename(self.model)
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2  # leave the CPU to the rest of the demo
            self._sess = ort.InferenceSession(str(self.model), opts, providers=["CPUExecutionProvider"])
            self._input = self._sess.get_inputs()[0].name

    def predict_jpeg(self, data: bytes) -> list[float]:
        """RGB face crop (any size, JPEG/PNG) -> 8 probabilities in CLASSES order."""
        self._ensure()
        bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("not an image")
        rgb = cv2.cvtColor(cv2.resize(bgr, (224, 224), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
        x = ((rgb.astype(np.float32) / 255.0 - _MEAN) / _STD).transpose(2, 0, 1)[None]
        z = self._sess.run(None, {self._input: x})[0][0]
        e = np.exp(z - z.max())
        return [round(float(v), 4) for v in e / e.sum()]
