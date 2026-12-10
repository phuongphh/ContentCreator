from __future__ import annotations

"""Drama writer v3: 5 beats, 3 typed openings, critic pass, one rewrite."""

import json
import logging
import os
import re
import sys

import anthropic

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import claude_compat
import config
import config_drama
from processors.ai_usage import log_token_usage
from processors.prompt_loader import load_prompt, render

logger = logging.getLogger(__name__)

BANNED_OPENING = "tôi có sai không"
BEAT_KEYS = ("opening", "context", "escalation", "turn", "ending")
SCORE_KEYS = ("opening", "beats", "turn", "naturalness")
V3_HARD_MIN_WORDS = 120
V3_HARD_MAX_WORDS = 320
BODY_MAX_CHARS = 3000


def _trim_middle(text: str, max_chars: int) -> str:
    """Keep head and tail (2/3 + 1/3) like the scoring step."""
    if len(text) <= max_chars:
        return text
    head = (max_chars * 2) // 3
    tail = max_chars - head
    return text[:head] + "\n[...]\n" + text[-tail:]


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(text).lower()).split())


def _parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        raise ValueError("no JSON object in reply")
    return json.loads(match.group())


def _call_model(prompt: str, model: str, max_tokens: int, label: str, story_id) -> dict:
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    message = client.messages.create(
        model=model,
        **claude_compat.request_options(model),
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    log_token_usage(label, story_id, message)
    return _parse_json(claude_compat.reply_text(message))


def _skeleton_of(story: dict) -> dict:
    meta = story.get("metadata")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = None
    if not isinstance(meta, dict):
        return {}
    skel = meta.get("skeleton")
    if not isinstance(skel, dict):
        scoring = meta.get("scoring")
        skel = scoring.get("skeleton") if isinstance(scoring, dict) else None
    return skel if isinstance(skel, dict) else {}


def _comments_of(story: dict) -> str:
    raw = story.get("raw_content") or ""
    marker = "TOP COMMENTS FROM REDDIT:"
    if marker in raw:
        return raw.split(marker, 1)[1].strip()[:2000]
    return ""


def _body_of(story: dict) -> str:
    raw = story.get("raw_content") or ""
    return _trim_middle(raw.split("\n\n---\nTOP COMMENTS FROM REDDIT:", 1)[0], BODY_MAX_CHARS)


def build_prompt(story: dict, fix_notes: str = "", fmt: str = "narrative") -> str:
    name = "writer_v3" if fmt == "narrative" else "writer_v3_%s" % fmt
    template = load_prompt("drama", name, version="v1")
    skeleton = json.dumps(_skeleton_of(story), ensure_ascii=False)
    return render(
        template,
        SKELETON=skeleton,
        COMMENTS=_comments_of(story) or "(không có)",
        RAW_CONTENT=_body_of(story),
        FIX_NOTES=fix_notes,
    )


def normalize_draft(draft: dict, fmt: str = "narrative") -> dict:
    """Validate a writer draft and build the final result. Raises ValueError."""
    beats = draft.get("beats")
    if not isinstance(beats, dict) or any(not beats.get(k) for k in BEAT_KEYS):
        raise ValueError("draft must have 5 beats: %s" % (BEAT_KEYS,))
    esc = beats.get("escalation")
    if isinstance(esc, list) and not 2 <= len(esc) <= 3:
        raise ValueError("escalation needs 2-3 steps")
    openings = []
    for o in draft.get("openings") or []:
        if isinstance(o, dict) and o.get("text") and o.get("type"):
            if _norm(o["text"]) != _norm(BANNED_OPENING):
                openings.append({"type": str(o["type"]).strip(), "text": str(o["text"]).strip()})
    if len(openings) != 3 or len({_norm(o["type"]) for o in openings}) != 3:
        raise ValueError("need exactly 3 opening candidates of 3 distinct types")
    q = draft.get("question") or {}
    if not all(isinstance(q.get(k), str) and q[k].strip() for k in ("text", "option_a", "option_b")):
        raise ValueError("question needs text and two options")
    script = str(draft.get("script") or "").strip()
    if not draft.get("title") or not draft.get("tags"):
        raise ValueError("title and tags required")
    question = "%s %s hay %s?" % (q["text"].strip().rstrip("?"), q["option_a"].strip(),
                                    q["option_b"].strip())
    if fmt != "narrative":
        return _normalize_dialogue(draft, fmt, beats, openings, q, question)
    # The question appears exactly once, at the end: strip any copy the model left in the body.
    script = script.replace(question, "").strip()
    qtext = q["text"].strip().rstrip("?")
    sentences = re.split(r"(?<=[.!?])\s+", script)
    if sentences and sentences[-1].endswith("?") and _norm(qtext) in _norm(sentences[-1]):
        script = " ".join(sentences[:-1]).strip()
    composed = script + "\n\n" + question
    words = len(composed.split())
    if not V3_HARD_MIN_WORDS <= words <= V3_HARD_MAX_WORDS:
        raise ValueError("script has %d words, outside %d-%d" % (
            words, V3_HARD_MIN_WORDS, V3_HARD_MAX_WORDS))
    return {
        "title": str(draft["title"]),
        "hook": openings[0]["text"],
        "script": composed,
        "vn_commentary": "",
        "vn_reactions": "",
        "thumbnail_prompt": str(draft.get("thumbnail_prompt") or draft["title"]),
        "tags": list(draft["tags"]),
        "beats": beats,
        "opening_candidates": openings,
        "question": {"text": q["text"].strip(), "option_a": q["option_a"].strip(),
                     "option_b": q["option_b"].strip()},
        "narrative_format": "narrative",
        "v3": True,
    }


def _strip_question_turns(turns: list[dict], question: str) -> list[dict]:
    """Remove model-written copies of the question, then restore A/B alternation."""
    qnorm = _norm(question)
    words = qnorm.split()
    pattern = re.compile(r"\W*".join(re.escape(w) for w in words) + r"\W*",
                         re.IGNORECASE) if words else None
    speakers = {}
    for t in turns:
        speakers.setdefault(t["speaker"], t)
    order = [t["speaker"] for t in turns[:1]] + [s for s in speakers if s != turns[0]["speaker"]]
    kept = []
    for t in turns:
        text = t["text"]
        if qnorm and qnorm in _norm(text):
            if _norm(text) == qnorm:
                continue
            text = pattern.sub(" ", text)
            text = " ".join(text.split())
            if not _norm(text):
                continue
        kept.append(dict(t, text=text))
    for i, t in enumerate(kept):
        src = speakers[order[i % 2]] if len(order) > 1 else t
        t["speaker"] = src["speaker"]
        t["display_name"] = src["display_name"]
        if src.get("gender"):
            t["gender"] = src["gender"]
    return kept


def _normalize_dialogue(draft, fmt, beats, openings, q, question) -> dict:
    from processors import drama_rewriter
    turns = drama_rewriter.parse_dialogue({"dialogue": draft.get("dialogue")})
    raw = draft.get("dialogue")
    if not turns or len(turns) != len(raw):
        raise ValueError("dialogue missing or malformed")
    issues = drama_rewriter.validate_dialogue(turns, fmt) + \
        drama_rewriter.dialogue_gender_issues(turns)
    if issues:
        raise ValueError("; ".join(issues))
    turns = _strip_question_turns(turns, question)
    if len(turns) < 2:
        raise ValueError("dialogue too short after removing question copy")
    turns[-1]["text"] = turns[-1]["text"].rstrip() + "\n" + question
    script = "\n\n".join(t["text"] for t in turns)
    words = len(script.split())
    if not V3_HARD_MIN_WORDS <= words <= V3_HARD_MAX_WORDS:
        raise ValueError("dialogue has %d words, outside %d-%d" % (
            words, V3_HARD_MIN_WORDS, V3_HARD_MAX_WORDS))
    return {
        "title": str(draft["title"]),
        "hook": openings[0]["text"],
        "script": script,
        "dialogue": turns,
        "vn_commentary": "",
        "vn_reactions": "",
        "thumbnail_prompt": str(draft.get("thumbnail_prompt") or draft["title"]),
        "tags": list(draft["tags"]),
        "beats": beats,
        "opening_candidates": openings,
        "question": {"text": q["text"].strip(), "option_a": q["option_a"].strip(),
                     "option_b": q["option_b"].strip()},
        "narrative_format": fmt,
        "v3": True,
    }


def critique(result: dict, story_id=None) -> tuple[dict, int]:
    """One cheap critic call. Returns (scores, best_opening_index)."""
    template = load_prompt("drama", "critic_v3", version="v1")
    prompt = render(template, DRAFT=json.dumps(
        {k: result[k] for k in ("beats", "opening_candidates", "script")}, ensure_ascii=False))
    reply = _call_model(prompt, config_drama.DRAMA_V3_CRITIC_MODEL,
                        config_drama.DRAMA_V3_CRITIC_MAX_TOKENS, "drama_critic_v3", story_id)
    scores = {k: float(reply.get(k, 0)) for k in SCORE_KEYS}
    idx = reply.get("best_opening_index", 0)
    idx = idx if isinstance(idx, int) and 0 <= idx < 3 else 0
    return scores, idx


def _passes(scores: dict) -> bool:
    return all(v >= config_drama.DRAMA_V3_MIN_SCORE for v in scores.values())


def _write_once(story: dict, fix_notes: str = "", fmt: str = "narrative") -> dict:
    prompt = build_prompt(story, fix_notes, fmt)
    draft = _call_model(prompt, config.SONNET_MODEL, config_drama.DRAMA_V3_MAX_TOKENS,
                        "drama_writer_v3", story.get("id"))
    return normalize_draft(draft, fmt)


def write_story_v3(story: dict, fmt: str = "narrative") -> tuple[str, dict | None]:
    """Returns ('approved', result), ('dropped', None) or ('retry', None). Never notifies.

    'dropped' only when a critic score was obtained and is still too low after the
    single rewrite; any technical failure on the final attempt gives 'retry'.
    """
    notes = ""
    technical = False
    for attempt in range(2):
        technical = False
        try:
            result = _write_once(story, notes, fmt)
            scores, idx = critique(result, story.get("id"))
        except Exception as e:  # noqa: BLE001
            logger.warning("Story %s v3 attempt %d failed: %s", story.get("id"), attempt + 1, e)
            notes = "\nLần trước bị lỗi: %s. Sửa lại.\n" % e
            technical = True
            continue
        if _passes(scores):
            result["hook"] = result["opening_candidates"][idx]["text"]
            result["critic_scores"] = scores
            return "approved", result
        weak = [k for k, v in scores.items() if v < config_drama.DRAMA_V3_MIN_SCORE]
        notes = "\nLần trước điểm thấp ở: %s. Viết lại tốt hơn.\n" % ", ".join(weak)
    if technical:
        logger.info("Story %s v3 left pending after technical failure", story.get("id"))
        return "retry", None
    logger.info("Story %s dropped by v3 critic", story.get("id"))
    return "dropped", None
