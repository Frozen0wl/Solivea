"""Align a patient's expression images to its neutral image, so switching/dissolving between emotions only
changes the expression, not the head position (separately generated images drift by up to ~25 px).

Uses landmarks that don't move with expression (eye corners, nose bridge, nose tip) and a similarity
transform (shift, scale, rotation). Images are overwritten in place; neutral.png is the reference.

  python avatar/align_set.py assets/faces/markus [--dry-run]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np

MODEL = Path(__file__).resolve().parent.parent / "web" / "public" / "mediapipe" / "face_landmarker.task"
STABLE = (33, 133, 362, 263, 168, 6, 1)  # outer/inner eye corners, nose bridge, nose tip


def landmarks(fl, bgr: np.ndarray) -> np.ndarray | None:
    import mediapipe as mp
    h, w = bgr.shape[:2]
    res = fl.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))
    if not res.face_landmarks:
        return None
    lm = res.face_landmarks[0]
    return np.array([(lm[i].x * w, lm[i].y * h) for i in STABLE], np.float32)


def main():
    import mediapipe as mp
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    d = Path(a.dir)
    fl = mp.tasks.vision.FaceLandmarker.create_from_options(
        mp.tasks.vision.FaceLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=str(MODEL))))
    ref_img = cv2.imread(str(d / "neutral.png"))
    ref = landmarks(fl, ref_img)
    if ref is None:
        raise SystemExit("no face in neutral.png")
    H, W = ref_img.shape[:2]
    for f in sorted(d.glob("*.png")):
        if f.name == "neutral.png":
            continue
        img = cv2.imread(str(f))
        if img.shape[:2] != (H, W):
            img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
        p = landmarks(fl, img)
        if p is None:
            print(f"  {f.name}: no face, skipped")
            continue
        M, _ = cv2.estimateAffinePartial2D(p, ref, method=cv2.LMEDS)
        before = float(np.linalg.norm(p - ref, axis=1).mean())
        out = cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        after_p = landmarks(fl, out)
        after = float(np.linalg.norm(after_p - ref, axis=1).mean()) if after_p is not None else float("nan")
        print(f"  {f.name:16s} stable-landmark offset {before:5.1f} px -> {after:4.1f} px "
              f"(shift {M[0, 2]:+.1f},{M[1, 2]:+.1f}, scale {np.hypot(M[0, 0], M[1, 0]):.3f})")
        if not a.dry_run:
            cv2.imwrite(str(f), out)


if __name__ == "__main__":
    main()
