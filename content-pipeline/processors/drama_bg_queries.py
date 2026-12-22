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


MAX_PHRASES_PER_BEAT = 3


def extract_bg_queries(draft) -> dict:
    """Valid {beat: phrase} pairs from a draft/result's `bg_queries` field.

    A beat value is either one phrase (legacy script) or a list of up to 3
    distinct phrases; invalid phrases are dropped, an all-invalid beat is omitted.
    """
    raw = draft.get("bg_queries") if isinstance(draft, dict) else None
    if not isinstance(raw, dict):
        return {}
    out = {}
    for beat in BEAT_KEYS:
        value = raw.get(beat)
        if isinstance(value, (list, tuple)):
            phrases = []
            for item in value:
                phrase = clean_bg_query(item)
                if phrase and phrase not in phrases:
                    phrases.append(phrase)
            if phrases:
                out[beat] = phrases[:MAX_PHRASES_PER_BEAT]
            continue
        phrase = clean_bg_query(value)
        if phrase:
            out[beat] = phrase
    return out


def _first_phrase(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def scene_query_sets(scenes: list[dict], bg_queries) -> list[list[str]]:
    """Per template scene: its 0-3 validated phrases (legacy single phrase -> 1)."""
    valid = extract_bg_queries({"bg_queries": bg_queries})
    out = []
    for s in scenes:
        value = valid.get(SCENE_TO_BEAT.get(s.get("type")))
        if value is None:
            out.append([])
        else:
            out.append(list(value) if isinstance(value, list) else [value])
    return out


def scene_contexts(scenes: list[dict], beats) -> list[str]:
    """Story text of each scene's beat (for the clip-scoring prompt); '' if unknown."""
    beats = beats if isinstance(beats, dict) else {}
    out = []
    for s in scenes:
        value = beats.get(SCENE_TO_BEAT.get(s.get("type")))
        if isinstance(value, (list, tuple)):
            value = " ".join(str(v) for v in value)
        out.append(str(value).strip() if value else "")
    return out


def scene_queries(scenes: list[dict], bg_queries) -> list[str | None]:
    """One validated phrase (or None) per template scene, via its beat."""
    raw = {"bg_queries": bg_queries}
    valid = extract_bg_queries(raw)
    return [_first_phrase(valid.get(SCENE_TO_BEAT.get(s.get("type")))) for s in scenes]
