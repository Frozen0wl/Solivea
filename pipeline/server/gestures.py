"""Head / gaze presets for the patient avatar (expanded to Ditto pose keyframes).

Directions are as the viewer (student) sees them. Degrees; see render/ditto_server.py PoseCtrl for signs.
A pose can be given to speak()/gesture() as:
  - a preset name:            "look_away_left"
  - a static pose (held):     {"yaw": -15, "roll": 6}
  - keyframes:                [{"t": 0, "yaw": 0}, {"t": 0.6, "yaw": -20, "gaze_x": -15}, ...]
"""
from __future__ import annotations

HOLD = {
    "neutral": {},
    # head angles kept moderate (warping one photo blurs with angle); the eyes carry the rest of the look
    "look_away_left": {"yaw": -18, "gaze_x": -22},
    "look_away_right": {"yaw": 18, "gaze_x": 22},
    "look_down": {"pitch": 11, "gaze_y": -15},
    "look_up": {"pitch": -8, "gaze_y": 14},
    "avoid_eye_contact": {"gaze_x": -16, "gaze_y": -8},   # eyes only, head stays
    "tilt_left": {"roll": -11},
    "tilt_right": {"roll": 11},
    "lean_in": {"pitch": 6},
}
# rhythmic moves: (seconds from start, target)
MOVES = {
    "nod": [(0.0, {"pitch": 15}), (0.35, {"pitch": -5}), (0.7, {"pitch": 13}), (1.05, {"pitch": -2}), (1.35, {"pitch": 0})],
    "shake": [(0.0, {"yaw": 12}), (0.3, {"yaw": -12}), (0.6, {"yaw": 10}), (0.9, {"yaw": -8}), (1.2, {"yaw": 0})],
}
PRESETS = sorted([*HOLD, *MOVES])
_FIELDS = ("yaw", "pitch", "roll", "gaze_x", "gaze_y")


def to_keys(pose, seconds: float | None = None) -> list[dict] | None:
    """Normalize a pose spec to keyframes. For held presets with a known duration (gestures), ease back
    to neutral 0.5 s before the end; while speaking, the pose is held for the whole utterance."""
    if pose is None:
        return None
    if isinstance(pose, str):
        if pose in MOVES:
            return [{"t": t, **tgt} for t, tgt in MOVES[pose]]
        if pose not in HOLD:
            raise ValueError(f"unknown pose preset {pose!r}; known: {', '.join(PRESETS)}")
        pose = HOLD[pose]
    if isinstance(pose, dict):
        keys = [{"t": 0.0, **{k: float(pose[k]) for k in _FIELDS if k in pose}}]
        if seconds and seconds > 1.0:
            keys.append({"t": seconds - 0.5, **{k: 0.0 for k in _FIELDS}})
        return keys
    if isinstance(pose, list):
        return [{"t": float(k.get("t", 0)), **{f: float(k[f]) for f in _FIELDS if f in k}} for k in pose][:64]
    raise ValueError("pose must be a preset name, a dict, or a list of keyframes")


def to_live(pose) -> dict:
    """Live target (no timing): preset name or dict."""
    if isinstance(pose, str):
        if pose not in HOLD:
            raise ValueError(f"live pose must be a held preset ({', '.join(HOLD)}) or a dict")
        pose = HOLD[pose]
    return {k: float(pose.get(k, 0.0)) for k in _FIELDS}
