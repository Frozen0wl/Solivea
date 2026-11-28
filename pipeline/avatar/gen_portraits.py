"""Pre-bake patient face images with FLUX.2-klein-4B (Apache-2.0). Runs on a lab GPU box.

  base:     text -> N candidate neutral portraits (pick one by eye)
  variants: chosen base portrait -> one edited image per emotion (same identity/framing)

Ditto wants: frontal head-and-shoulders, face ~40% of frame height, plain background, mouth closed.

Usage (on the box):
  python gen_portraits.py base     --scenario mark.json --out out/mark --n 4
  python gen_portraits.py variants --scenario mark.json --out out/mark --base out/mark/base_2.png
  python gen_portraits.py variants --scenario mark.json --out out/mark --base /path/any_photo.jpg [--restyle]
  (any photo: face is detected, rotated upright, cropped/padded to head-and-shoulders first)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import torch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from emotions import EmotionSet  # noqa: E402

MODEL = "/var/tmp/toyi_solivea/models/flux2-klein-4b"
SIZE = 768
FRAMING = ("photorealistic studio portrait photo, head and shoulders, facing the camera directly, "
           "eyes looking into the lens, centered, soft even lighting, plain light-grey background, "
           "sharp focus, natural skin texture")


def load():
    from diffusers import Flux2KleinPipeline
    pipe = Flux2KleinPipeline.from_pretrained(MODEL, torch_dtype=torch.bfloat16)
    if torch.cuda.get_device_properties(0).total_memory < 24e9:
        pipe.enable_model_cpu_offload()  # 16 GB cards: text encoder + transformer don't fit together
    else:
        pipe.to("cuda")
    pipe.set_progress_bar_config(disable=True)
    return pipe


def gen(pipe, prompt, image=None, seed=0):
    g = torch.Generator("cuda").manual_seed(seed)
    t = time.perf_counter()
    out = pipe(prompt=prompt, image=image, height=SIZE, width=SIZE, num_inference_steps=4,
               guidance_scale=1.0, generator=g).images[0]
    print(f"  {time.perf_counter() - t:.1f}s", flush=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["base", "variants"])
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--base")
    ap.add_argument("--n", type=int, default=4)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--no-normalize", action="store_true", help="input is already a framed portrait")
    ap.add_argument("--restyle", action="store_true", help="re-render normalized photo as a clean studio portrait")
    a = ap.parse_args()

    sc = json.loads(Path(a.scenario).read_text())
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    pipe = load()

    if a.mode == "base":
        prompt = f"{FRAMING}. {sc['appearance']}, a calm neutral expression, lips closed."
        for i in range(a.n):
            print(f"base {i}", flush=True)
            gen(pipe, prompt, seed=a.seed + i).save(out / f"base_{i}.png")
        return

    if a.no_normalize:
        base = Image.open(a.base).convert("RGB").resize((SIZE, SIZE), Image.LANCZOS)
    else:
        import cv2
        from normalize import normalize
        arr, info = normalize(cv2.imread(a.base), SIZE)  # raises on no face / several faces
        print("normalize:", info, flush=True)
        base = Image.fromarray(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))
        base.save(out / "normalized.png")
    if a.restyle:
        print("restyle", flush=True)
        base = gen(pipe, "Turn this into a clean photorealistic studio portrait of the exact same person: same face, "
                         "identity, age, hairstyle and clothing, same calm expression with lips closed, head and "
                         "shoulders, facing the camera, soft even lighting, plain light-grey background.",
                   image=base, seed=a.seed)
    base.save(out / "neutral.png")
    emos = EmotionSet.from_scenario(sc.get("emotions")).all()
    for name, e in emos.items():
        if name == "neutral":
            continue
        print(f"variant {name}", flush=True)
        prompt = (f"Change only the facial expression of this person to {e.face}. Keep the exact same person, "
                  "identity, hairstyle, clothing, head position, camera framing, lighting and background.")
        gen(pipe, prompt, image=base, seed=a.seed).save(out / f"{name}.png")


if __name__ == "__main__":
    main()
