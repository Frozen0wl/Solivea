"""Latency/quality probe for ditto_server: stream a wav, collect frames, report timings, write an mp4.

  python test_client.py --url ws://127.0.0.1:8765 --wav speech.wav --face mark/anxious --emo 2 4 --out out.mp4
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import subprocess
import tempfile
import time

import numpy as np

HEADER = struct.Struct("<IId")


def load_wav_16k(path: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype="<f4")


async def main(a):
    import websockets

    pcm = load_wav_16k(a.wav)
    async with websockets.connect(a.url, max_size=2**24, compression=None) as ws:
        frames: list[tuple[float, bytes]] = []
        t0 = time.perf_counter()
        await ws.send(json.dumps({"type": "start", "utt": 1, "face": a.face, "emo": a.emo}))
        print("started:", await ws.recv(), f"{(time.perf_counter() - t0) * 1000:.0f}ms")
        t_audio = time.perf_counter()
        step = int(16000 * a.chunk_ms / 1000)

        async def pump():
            for i in range(0, len(pcm), step):  # simulate TTS: chunks arrive faster than real time
                await ws.send(pcm[i:i + step].astype("<f4").tobytes())
                await asyncio.sleep(a.chunk_ms / 1000 / a.speedup)
            await ws.send(json.dumps({"type": "end"}))

        pt = asyncio.create_task(pump())
        async for msg in ws:
            if isinstance(msg, bytes):
                utt, idx, _ = HEADER.unpack_from(msg)
                frames.append((time.perf_counter() - t_audio, msg[HEADER.size:]))
            else:
                m = json.loads(msg)
                print("server:", m)
                if m["type"] in ("done", "error"):
                    break
        await pt

    dur = len(pcm) / 16000
    arr = np.array([t for t, _ in frames])
    print(f"audio {dur:.2f}s -> {len(frames)} frames (expect ~{dur * 25:.0f})")
    print(f"first frame after first audio byte: {arr[0] * 1000:.0f} ms; last frame at {arr[-1]:.2f}s")
    # stall check: would a 25 fps player starting at first frame ever run dry?
    lag = max(t - (arr[0] + i / 25) for i, t in enumerate(arr))
    print(f"max lateness vs 25fps schedule starting at first frame: {lag * 1000:.0f} ms "
          f"(<=0 means smooth; else add that much playout buffer)")
    if a.out:
        with tempfile.TemporaryDirectory() as d:
            for i, (_, jpg) in enumerate(frames):
                open(os.path.join(d, f"{i:05d}.jpg"), "wb").write(jpg)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", "25", "-i", f"{d}/%05d.jpg",
                            "-i", a.wav, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                            a.out], check=True)
        print("wrote", a.out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8765")
    ap.add_argument("--wav", required=True)
    ap.add_argument("--face", default="mark/neutral")
    ap.add_argument("--emo", type=int, nargs="+", default=[4])
    ap.add_argument("--chunk-ms", type=int, default=200)
    ap.add_argument("--speedup", type=float, default=3.0)
    ap.add_argument("--out")
    asyncio.run(main(ap.parse_args()))
