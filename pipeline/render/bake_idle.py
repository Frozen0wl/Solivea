"""Pre-render a short idle loop (breathing, blinks, small head motion) per face variant, so the patient
doesn't freeze while the student talks. Ditto is driven with silence; the clip is played forward then
backward (ping-pong), which loops without a visible jump.

Needs exclusive access to the renderer (stop the media server first).

  python render/bake_idle.py --patient mark [--seconds 5]
  -> assets/idle/mark/<emotion>.mp4
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from emotions import EmotionSet  # noqa: E402
from eval_render import Client  # noqa: E402


async def main(a):
    import websockets
    sc = json.loads((ROOT / "scenarios" / f"{a.patient}.json").read_text())
    emos = EmotionSet.from_scenario(sc.get("emotions")).all()
    faces = sorted(p.stem for p in (ROOT / "assets" / "faces" / a.patient).glob("*.png"))
    out_dir = ROOT / "assets" / "idle" / a.patient
    out_dir.mkdir(parents=True, exist_ok=True)
    silence = np.zeros(int(16000 * a.seconds), np.float32)
    async with websockets.connect(a.url, max_size=2**24, compression=None) as ws:
        c = Client(ws)
        for face in faces:
            emo = emos[face].ditto if face in emos else (4,)
            frames, _, st = await c.render(f"{a.patient}/{face}", emo, silence, speedup=50)
            frames = [j for _, j in frames][5:-12]  # drop settle-in and the end-of-stream tail
            loop = frames + frames[-2:0:-1]          # ping-pong
            with tempfile.TemporaryDirectory() as d:
                for i, j in enumerate(loop):
                    Path(d, f"{i:05d}.jpg").write_bytes(j)
                dst = out_dir / f"{face}.mp4"
                subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", "25", "-i", f"{d}/%05d.jpg",
                                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", "-movflags", "+faststart",
                                "-an", str(dst)], check=True)
            print(f"{face}: {len(loop)} frames -> {dst.relative_to(ROOT)} ({dst.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--patient", default="mark")
    ap.add_argument("--url", default="ws://127.0.0.1:8765")
    ap.add_argument("--seconds", type=float, default=5)
    asyncio.run(main(ap.parse_args()))
