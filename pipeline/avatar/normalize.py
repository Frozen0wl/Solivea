"""Normalize any input photo (close-up portrait, passport photo, wide video frame) to the framing
Ditto and the expression editor expect: square, one frontal face, face height ~40% of the frame,
eyes a bit above center, head and shoulders visible.

Rejects images with no face or with several similarly-sized faces (ambiguous patient).
Missing borders (face too close to the image edge) are filled by edge-replicate + blur; for a
cleaner result run the FLUX.2-klein "restyle" pass afterwards (gen_portraits.py variants --restyle).

  python normalize.py in.jpg out.png [--size 768]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np

MODEL = Path(__file__).resolve().parent.parent / "web" / "public" / "mediapipe" / "face_landmarker.task"
FACE_FRAC = 0.40   # forehead->chin height as a fraction of the output side
CENTER_Y = 0.46    # face center (between forehead and chin) as a fraction of output height


class NoFace(ValueError):
    pass


class ManyFaces(ValueError):
    pass


def _detect_once(fl, rgb, x0=0, y0=0):
    import mediapipe as mp
    h, w = rgb.shape[:2]
    res = fl.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb)))
    out = []
    for lm in res.face_landmarks:
        pts = np.array([(p.x * w + x0, p.y * h + y0) for p in lm])
        top, chin = pts[10], pts[152]          # forehead top / chin
        out.append({"pts": pts, "top": top, "chin": chin, "height": float(np.linalg.norm(chin - top)),
                    "center": (top + chin) / 2})
    return out


def detect(rgb: np.ndarray, model: Path = MODEL):
    """Whole image first; if nothing is found (MediaPipe's detector is short-range, so small faces
    in wide shots are missed), search overlapping square tiles at 1/2 and 1/3 of the short side."""
    import mediapipe as mp
    opts = mp.tasks.vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(model)), num_faces=4,
        min_face_detection_confidence=0.4)
    h, w = rgb.shape[:2]
    with mp.tasks.vision.FaceLandmarker.create_from_options(opts) as fl:
        faces = _detect_once(fl, rgb)
        for div in (1, 2, 3):
            if faces:
                break
            t = min(h, w) // div
            for y in range(0, max(h - t, 0) + 1, max(t // 2, 1)):
                for x in range(0, max(w - t, 0) + 1, max(t // 2, 1)):
                    faces += _detect_once(fl, rgb[y:y + t, x:x + t], x, y)
    # tiles overlap: merge detections of the same face
    merged: list[dict] = []
    for f in sorted(faces, key=lambda f: -f["height"]):
        if all(np.linalg.norm(f["center"] - g["center"]) > 0.5 * g["height"] for g in merged):
            merged.append(f)
    return merged


def normalize(img_bgr: np.ndarray, size: int = 768, model: Path = MODEL, A: np.ndarray | None = None
              ) -> tuple[np.ndarray, dict]:
    """Frame one photo. Pass `A` (from a previous call's info["A"]) to apply the exact same crop to another
    image of the same shot, e.g. the other expressions of a patient, so framing doesn't jump between them."""
    if A is not None:
        return _warp(img_bgr, np.asarray(A, np.float64), size), {"A": np.asarray(A).tolist(), "reused": True}
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    faces = detect(rgb, model)
    if not faces:
        raise NoFace("no usable face found (needs a roughly frontal face)")
    faces.sort(key=lambda f: -f["height"])
    if len(faces) > 1 and faces[1]["height"] > 0.6 * faces[0]["height"]:
        raise ManyFaces(f"{len(faces)} faces of similar size; crop the image to the patient first")
    f = faces[0]

    # roll: rotate so the forehead->chin axis is vertical
    d = f["chin"] - f["top"]
    angle = np.degrees(np.arctan2(d[0], d[1]))
    cx, cy = f["center"]
    side = f["height"] / FACE_FRAC
    M = cv2.getRotationMatrix2D((float(cx), float(cy)), -angle, 1.0)
    # shift so the face center lands at (size/2, CENTER_Y*size) after scaling
    s = size / side
    M = np.vstack([M, [0, 0, 1]])
    T = np.array([[s, 0, size / 2 - s * cx], [0, s, CENTER_Y * size - s * cy], [0, 0, 1]])
    A = (T @ M)[:2]
    out, filled = _warp(img_bgr, A, size, with_fill=True)
    info = {"faces": len(faces), "roll_deg": round(float(angle), 1), "scale": round(s, 3),
            "filled_frac": round(filled, 3), "source_face_px": round(f["height"]), "A": A.tolist()}
    if filled > 0.3:
        info["warning"] = "tight crop: much of the frame was invented; use --restyle"
    if f["height"] < 80:
        info["warning"] = "face is small in the source; result will be soft"
    return out, info


def _warp(img_bgr: np.ndarray, A: np.ndarray, size: int, with_fill: bool = False):
    # invented pixels get the photo's own border colour (not replicated streaks), softly blended;
    # --restyle in gen_portraits.py then paints plausible shoulders/background into them
    edge = np.concatenate([img_bgr[0], img_bgr[-1], img_bgr[:, 0], img_bgr[:, -1]])
    bg = tuple(int(v) for v in np.median(edge, axis=0))
    out = cv2.warpAffine(img_bgr, A, (size, size), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                         borderValue=bg)
    mask = cv2.warpAffine(np.full(img_bgr.shape[:2], 255, np.uint8), A, (size, size),
                          flags=cv2.INTER_NEAREST, borderValue=0)
    filled = float((mask == 0).mean())
    if filled > 0:
        alpha = cv2.GaussianBlur(cv2.erode((mask > 0).astype(np.float32), np.ones((9, 9))), (0, 0), 8)[..., None]
        out = (out * alpha + np.array(bg, np.float32) * (1 - alpha)).astype(np.uint8)
    return (out, filled) if with_fill else out


def main():
    ap = argparse.ArgumentParser(description="frame one photo, or a patient's whole face set with one shared crop")
    ap.add_argument("src", help="image, or a directory of <emotion>.png (uses neutral.png's crop for all)")
    ap.add_argument("dst", help="output image, or output directory")
    ap.add_argument("--size", type=int, default=768)
    a = ap.parse_args()
    src = Path(a.src)
    if src.is_dir():
        dst = Path(a.dst)
        dst.mkdir(parents=True, exist_ok=True)
        ref = src / "neutral.png"
        _, info = normalize(cv2.imread(str(ref)), a.size)
        print("crop from neutral.png:", {k: v for k, v in info.items() if k != "A"})
        for f in sorted(src.glob("*.png")):
            out, _ = normalize(cv2.imread(str(f)), a.size, A=np.array(info["A"]))
            cv2.imwrite(str(dst / f.name), out)
            print("  ", f.name)
        return
    img = cv2.imread(a.src)
    if img is None:
        raise SystemExit(f"cannot read {a.src}")
    out, info = normalize(img, a.size)
    cv2.imwrite(a.dst, out)
    print({k: v for k, v in info.items() if k != "A"})


if __name__ == "__main__":
    main()
