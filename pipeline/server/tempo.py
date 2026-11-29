"""Speed speech up without changing the pitch (streaming WSOLA, numpy only).

ElevenLabs v3 ignores voice_settings.speed (measured: 1.0 / 1.1 / 1.2 gave 7.1 / 7.7 / 7.4 s for the same
sentence), so the media server stretches the audio itself before it goes to the browser and the renderer.
Adds ~55 ms of look-ahead per sentence; ~0.3 ms of CPU per 20 ms of audio.
"""
from __future__ import annotations

from typing import AsyncIterator

import numpy as np

N = 1024        # frame (43 ms at 24 kHz)
HS = N // 2     # synthesis hop: 50 % overlap, periodic Hann sums to 1
TOL = 256       # search +-10 ms around the nominal position for the best-matching frame
WIN = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N) / N)).astype(np.float32)


class Stretcher:
    """Feed float32 mono chunks, get time-compressed chunks back (rate 1.15 = 15 % faster)."""

    def __init__(self, rate: float):
        self.rate = rate
        self.ha = HS * rate          # analysis hop
        self.x = np.zeros(0, np.float32)
        self.out = np.zeros(N, np.float32)
        self.k = 0                   # next frame index
        self.prev = None             # input position of the previous frame
        self.emitted = 0

    def _frame(self, x: np.ndarray) -> None:
        nom = int(round(self.k * self.ha))
        if self.prev is None:
            pos = nom
        else:
            nat = self.prev + HS     # where the previous frame would naturally continue
            lo, hi = max(0, nom - TOL), nom + TOL
            region = x[lo:hi + N]
            target = x[nat:nat + N]
            pos = lo + int(np.argmax(np.correlate(region, target, "valid"))) if len(region) > N and len(target) == N else nom
        seg = x[pos:pos + N]
        if len(seg) < N:
            seg = np.pad(seg, (0, N - len(seg)))
        o = self.k * HS
        if len(self.out) < o + N:
            self.out = np.pad(self.out, (0, o + N - len(self.out) + 8 * N))
        self.out[o:o + N] += seg * WIN
        self.prev = pos
        self.k += 1

    def _need(self) -> int:
        """Input length the next frame needs (search window and the previous frame's continuation)."""
        need = int(round(self.k * self.ha)) + TOL + N
        return need if self.prev is None else max(need, self.prev + HS + N)

    def _emit(self, upto: int) -> np.ndarray:
        chunk = self.out[self.emitted:upto].copy()
        self.emitted = max(self.emitted, upto)
        return chunk

    def feed(self, pcm: np.ndarray) -> np.ndarray:
        self.x = np.concatenate([self.x, pcm.astype(np.float32, copy=False)])
        while self._need() <= len(self.x):
            self._frame(self.x)
        return self._emit(self.k * HS) if self.k else np.zeros(0, np.float32)

    def flush(self) -> np.ndarray:
        total = int(len(self.x) / self.rate)
        while self.k * HS < total:
            self._frame(self.x)
        return self._emit(max(total, self.emitted))


async def faster(source: AsyncIterator[np.ndarray], rate: float) -> AsyncIterator[np.ndarray]:
    if abs(rate - 1.0) < 0.01:
        async for pcm in source:
            yield pcm
        return
    s = Stretcher(rate)
    async for pcm in source:
        out = s.feed(pcm)
        if len(out):
            yield out
    out = s.flush()
    if len(out):
        yield out
