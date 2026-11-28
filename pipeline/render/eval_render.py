"""Renderer checks: A/V offset, interrupt recovery, every face variant, emo conditioning on/off.

  python eval_render.py --url ws://127.0.0.1:8765 --wav speech.wav --out evaldir
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from emotions import EmotionSet  # noqa: E402

HEADER = struct.Struct("<IId")
SR = 16000


def load(path):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype="<f4")


class Client:
    def __init__(self, ws):
        self.ws, self.utt = ws, 0

    async def render(self, face, emo, pcm, speedup=3.0, interrupt_after=None):
        """Returns (frames[(t, jpg)], first_frame_s, status)."""
        self.utt += 1
        utt = self.utt
        await self.ws.send(json.dumps({"type": "start", "utt": utt, "face": face, "emo": list(emo)}))
        frames, t0 = [], None
        step = SR // 5

        async def pump():
            nonlocal t0
            t0 = time.perf_counter()
            for i in range(0, len(pcm), step):
                await self.ws.send(pcm[i:i + step].astype("<f4").tobytes())
                await asyncio.sleep(0.2 / speedup)
            await self.ws.send(json.dumps({"type": "end"}))
            if interrupt_after is not None:
                await asyncio.sleep(interrupt_after)
                await self.ws.send(json.dumps({"type": "interrupt"}))

        task = asyncio.create_task(pump())
        status = None
        async for msg in self.ws:
            if isinstance(msg, bytes):
                u, i, _ = HEADER.unpack_from(msg)
                if u == utt:
                    frames.append((time.perf_counter() - t0, msg[HEADER.size:]))
                continue
            m = json.loads(msg)
            if m.get("utt") != utt and m["type"] != "error":
                continue
            if m["type"] in ("done", "interrupted", "error"):
                status = m
                break
        await task
        return frames, (frames[0][0] if frames else None), status


def decode(jpg):
    import cv2
    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_GRAYSCALE).astype(np.float32)


def mouth_motion(frames):
    """Mean abs diff of the mouth box vs. frame 0 (faces are centered, so a fixed box works)."""
    ref = decode(frames[0][1])
    h, w = ref.shape
    box = (slice(int(h * .50), int(h * .64)), slice(int(w * .40), int(w * .60)))
    return np.array([np.abs(decode(j)[box] - ref[box]).mean() for _, j in frames])


def sheet(paths_frames, out, idx=(20, 45, 70)):
    import cv2
    rows = []
    for _, frames in paths_frames:
        tiles = [cv2.resize(cv2.imdecode(np.frombuffer(frames[min(i, len(frames) - 1)][1], np.uint8), 1), (192, 192))
                 for i in idx]
        rows.append(np.hstack(tiles))
    cv2.imwrite(out, np.vstack(rows))


async def main(a):
    import websockets
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    speech = load(a.wav)
    async with websockets.connect(a.url, max_size=2**24, compression=None) as ws:
        c = Client(ws)

        # 1) A/V offset: 1 s silence then speech; the mouth should start moving at frame ~25
        pcm = np.concatenate([np.zeros(SR, np.float32), speech])
        frames, ff, st = await c.render("mark/neutral", [4], pcm)
        mm = mouth_motion(frames)
        thr = mm[:20].mean() + 4 * mm[:20].std() + 0.5
        onset = int(np.argmax(mm > thr))
        print(f"[av] {len(frames)} frames for {len(pcm) / SR:.2f}s audio (expect {len(pcm) / SR * 25:.0f}); "
              f"mouth onset frame {onset} (speech starts at frame 25) -> offset {(onset - 25) * 40:+d} ms")
        print("[av] mouth motion frames 15..40:", np.round(mm[15:41], 1).tolist())

        # 2) interrupt: long clip, interrupt 0.5 s after end, then time the next utterance
        long = np.concatenate([speech] * 3)
        t = time.perf_counter()
        frames, ff, st = await c.render("mark/anxious", [2, 4], long, speedup=50, interrupt_after=0.5)
        print(f"[interrupt] status={st} after {time.perf_counter() - t:.2f}s, {len(frames)} frames of "
              f"{len(long) / SR * 25:.0f}")
        t = time.perf_counter()
        frames, ff, st = await c.render("mark/neutral", [4], speech)
        print(f"[interrupt] next utterance first frame {ff * 1000:.0f} ms, status={st['type']}")

        # 3) every face with its own emo; 4) emo conditioning on/off on two faces
        emos = EmotionSet.from_scenario(json.load(open(a.scenario)).get("emotions")).all()
        runs = []
        for name, e in emos.items():
            frames, ff, st = await c.render(f"mark/{name}", e.ditto, speech)
            runs.append((name, frames))
            print(f"[face] {name:12s} emo={e.ditto} first={ff * 1000:.0f}ms frames={len(frames)}")
        sheet(runs, str(out / "faces.jpg"))
        ab = []
        for name in ("anxious", "relieved"):
            for emo in ([4], list(emos[name].ditto)):
                frames, _, _ = await c.render(f"mark/{name}", emo, speech)
                ab.append((f"{name}-{emo}", frames))
        sheet(ab, str(out / "emo_ab.jpg"))
        print("[emo] rows: anxious emo4, anxious mix, relieved emo4, relieved mix ->", out / "emo_ab.jpg")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8765")
    ap.add_argument("--wav", required=True)
    ap.add_argument("--scenario", default=str(Path(__file__).resolve().parent.parent / "scenarios/mark.json"))
    ap.add_argument("--out", default="eval_out")
    asyncio.run(main(ap.parse_args()))
