"""Headless end-to-end check of the media server: speak -> audio + frames, with timings.

  python -m server.smoke --url ws://127.0.0.1:8100/ws/patient?patient=mark --out /tmp/turn.mp4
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

FRAME_HDR = struct.Struct("<II")

TURNS = [
    [{"text": "Honestly, it's probably nothing. It's this burning in my chest, since last night.", "emotion": "anxious"}],
    [{"text": "I had a pizza and two coffees, that's all.", "emotion": "embarrassed"},
     {"text": "My brother had a heart attack last year, you know. We're twins.", "emotion": "sad"}],
]


async def main(a):
    import websockets
    async with websockets.connect(a.url, max_size=2**24) as ws:
        print(json.loads(await ws.recv()))
        for n, segs in enumerate(TURNS, 1):
            t0 = time.perf_counter()
            await ws.send(json.dumps({"type": "speak", "turn": n, "segments": segs[:1], "final": len(segs) == 1}))
            if len(segs) > 1:  # sentence-streaming: second sentence arrives a bit later
                await asyncio.sleep(0.3)
                await ws.send(json.dumps({"type": "speak", "turn": n, "segments": segs[1:], "final": True}))
            audio, frames, t_audio, t_frame = [], [], None, None
            async for msg in ws:
                if isinstance(msg, bytes):
                    if msg[:1] == b"\x01":
                        t_audio = t_audio or time.perf_counter() - t0
                        audio.append(np.frombuffer(msg[1:], dtype="<f4"))
                    else:
                        t_frame = t_frame or time.perf_counter() - t0
                        frames.append(msg[1 + FRAME_HDR.size:])
                    continue
                m = json.loads(msg)
                print(" ", m)
                if m["type"] in ("turn_end", "error"):
                    break
            pcm = np.concatenate(audio) if audio else np.zeros(0, np.float32)
            print(f"turn {n}: first audio {t_audio * 1000:.0f} ms, first frame "
                  f"{(t_frame or float('nan')) * 1000:.0f} ms, audio {len(pcm) / 24000:.2f}s, frames {len(frames)}")
            if a.out and frames:
                out = a.out.replace(".mp4", f"_{n}.mp4")
                with tempfile.TemporaryDirectory() as d:
                    for i, j in enumerate(frames):
                        open(f"{d}/{i:05d}.jpg", "wb").write(j)
                    pcm.astype("<f4").tofile(f"{d}/a.f32")
                    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", "25", "-i", f"{d}/%05d.jpg",
                                    "-f", "f32le", "-ar", "24000", "-ac", "1", "-i", f"{d}/a.f32",
                                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", out], check=True)
                print("  wrote", out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8100/ws/patient?patient=mark")
    ap.add_argument("--out")
    asyncio.run(main(ap.parse_args()))
