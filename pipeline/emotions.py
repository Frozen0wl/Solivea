"""Ground emotion set shared by every part of the avatar pipeline.

Each patient emotion maps to:
  - voice: Voxtral TTS 3 inline tag value (`[emotion=<voice>]`), None = let the model infer from text
  - ditto: Ditto emotion class mix (0 Angry, 1 Disgust, 2 Fear, 3 Happy, 4 Neutral, 5 Sad, 6 Surprise, 7 Contempt)
  - face:  prompt fragment used to pre-bake the source-image variant (mouth stays closed so lip-sync works)

Scenarios may declare extra emotions, but each must name a `fallback` from GROUND so every
component (face variant, voice tag, Ditto conditioning) always has something to render.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Emotion:
    name: str
    voice: str | None
    ditto: tuple[int, ...]
    face: str
    fallback: str | None = None  # only for scenario-defined emotions


GROUND: dict[str, Emotion] = {
    e.name: e
    for e in [
        Emotion("neutral", None, (4,),
                "a calm, neutral, attentive expression, relaxed brows, lips gently closed"),
        Emotion("anxious", "anxious", (2, 4),
                "a worried, anxious expression, raised inner eyebrows, slightly tense forehead, lips closed"),
        Emotion("sad", "sad", (5,),
                "a sad, downcast expression, drooping eyelids, corners of the mouth turned down, lips closed"),
        Emotion("pain", "tense", (2, 5),
                "a pained, uncomfortable grimace, furrowed brows, squinting eyes, lips pressed together"),
        Emotion("frustrated", "frustrated", (0, 4),
                "a frustrated, irritated expression, lowered furrowed brows, tight lips"),
        Emotion("relieved", "grateful", (3, 4),
                "a relieved, softly smiling expression, relaxed eyes, gentle closed-mouth smile"),
    ]
}


@dataclass
class EmotionSet:
    """Ground set plus scenario-defined extras, with fallback resolution."""

    extra: dict[str, Emotion] = field(default_factory=dict)

    @classmethod
    def from_scenario(cls, spec: list[dict] | None) -> "EmotionSet":
        extra = {}
        for d in spec or []:
            fb = d.get("fallback")
            if fb not in GROUND:
                raise ValueError(f"scenario emotion {d['name']!r} needs a fallback from {list(GROUND)}")
            base = GROUND[fb]
            extra[d["name"]] = Emotion(
                d["name"], d.get("voice", base.voice), tuple(d.get("ditto", base.ditto)),
                d.get("face", base.face), fb)
        return cls(extra)

    def all(self) -> dict[str, Emotion]:
        return {**GROUND, **self.extra}

    def resolve(self, name: str | None) -> Emotion:
        """Unknown or missing emotion -> neutral, never an error mid-conversation."""
        return self.all().get(name or "neutral", GROUND["neutral"])

    def face_key(self, name: str, available: set[str]) -> str:
        """Pick the pre-baked face variant; fall back to the ground emotion, then neutral."""
        e = self.resolve(name)
        for k in (e.name, e.fallback, "neutral"):
            if k and k in available:
                return k
        raise KeyError("no neutral face variant baked")
