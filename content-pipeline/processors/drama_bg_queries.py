from __future__ import annotations

"""Stock-clip search phrases for the drama "clip background" experiment.

The v3 writer adds one short English phrase per beat. Phrases must describe
faceless atmosphere (objects, places, light, hands) — never faces, portraits or
people looking at the camera. Invalid/missing phrases are dropped silently: the
script stays valid and that scene simply uses its photo background.
"""

import re

BEAT_KEYS = ("opening", "context", "escalation", "turn", "ending")

# Template scene type -> beat that supplies its search phrase.
SCENE_TO_BEAT = {
    "hook": "opening",
    "setup": "context",
    "escalation": "escalation",
    "twist": "turn",
    "reflection_cta": "ending",
}

MIN_WORDS = 2
MAX_WORDS = 5

_BANNED_WORDS = frozenset({
    "face", "faces", "faced", "facial", "portrait", "portraits", "selfie",
    "headshot", "headshots", "closeup", "smile", "smiles", "smiling", "look",
    "looks", "looking", "stare", "stares", "staring", "gaze", "gazing",
    "camera", "eye", "eyes", "lips", "expression", "expressions", "posing",
    "pose", "poses", "profile", "model", "man", "men", "woman", "women",
    "girl", "boy", "person", "people", "lady", "guy", "child", "kid", "baby",
    "couple", "teen", "teenager", "student", "businessman", "businesswoman",
    "mother", "father", "mom", "dad", "bride", "groom",
})
_BANNED_PHRASES = ("close up", "looking at", "to camera", "head and shoulders")


def clean_bg_query(value) -> str | None:
    """Return a normalized valid phrase, or None when absent/invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip().strip("\"'`.,;:!?").lower()
    if not text or not re.fullmatch(r"[a-z][a-z' -]*", text):
        return None  # empty, non-English or containing digits/symbols
    words = re.findall(r"[a-z']+", text)
    if not MIN_WORDS <= len(words) <= MAX_WORDS:
        return None
    flat = " ".join(re.findall(r"[a-z]+", text))
    tokens = set(flat.split())
    if tokens & _BANNED_WORDS or any(p in flat for p in _BANNED_PHRASES):
        return None
    return " ".join(words)


def extract_bg_queries(draft) -> dict[str, str]:
    """Valid {beat: phrase} pairs from a draft/result's `bg_queries` field."""
    raw = draft.get("bg_queries") if isinstance(draft, dict) else None
    if not isinstance(raw, dict):
        return {}
    out = {}
    for beat in BEAT_KEYS:
        phrase = clean_bg_query(raw.get(beat))
        if phrase:
            out[beat] = phrase
    return out


def scene_queries(scenes: list[dict], bg_queries) -> list[str | None]:
    """One validated phrase (or None) per template scene, via its beat."""
    raw = {"bg_queries": bg_queries}
    valid = extract_bg_queries(raw)
    return [valid.get(SCENE_TO_BEAT.get(s.get("type"))) for s in scenes]
