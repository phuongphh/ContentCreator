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
QUESTION_MAX_WORDS = 20
_LAST_REPLY = [""]
RAW_REPLY_CHARS = 600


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
    text = claude_compat.reply_text(message)
    _LAST_REPLY[0] = text or ""
    return _parse_json(text)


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


def _first_draft_block(first_draft: dict | None) -> str:
    if not first_draft:
        return ""
    body = first_draft.get("dialogue") or first_draft.get("script")
    q = (first_draft.get("question") or {}).get("text")
    if isinstance(body, list) and q and body and isinstance(body[-1], dict):
        last = dict(body[-1])
        text = str(last.get("text", "")).rstrip()
        if text.endswith(q):
            last["text"] = text[:-len(q)].rstrip()
        body = list(body[:-1]) + [last]
    payload = {"body": body, "opening_candidates": first_draft.get("opening_candidates"),
               "beats": first_draft.get("beats")}
    return ("\nĐÂY LÀ BẢN NHÁP ĐẦU TIÊN (toàn bộ):\n%s\n"
            "Hãy SỬA bản nháp này theo các chỉ dẫn bên dưới, GIỮ NGUYÊN mọi phần mà "
            "chỉ dẫn không nhắc tới.\n") % json.dumps(payload, ensure_ascii=False)


def build_prompt(story: dict, fix_notes: str = "", fmt: str = "narrative",
                 first_draft: dict | None = None) -> str:
    name = "writer_v3" if fmt == "narrative" else "writer_v3_%s" % fmt
    # v5 adds the per-beat clip-search field; only the opt-in background
    # experiment pays for it, everything else keeps the original v4 prompt.
    version = "v5" if config_drama.DRAMA_BG_VIDEO_ENABLED else "v4"
    template = load_prompt("drama", name, version=version)
    skeleton = json.dumps(_skeleton_of(story), ensure_ascii=False)
    return render(
        template,
        SKELETON=skeleton,
        COMMENTS=_comments_of(story) or "(không có)",
        RAW_CONTENT=_body_of(story),
        FIRST_DRAFT=_first_draft_block(first_draft),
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
    if not isinstance(q, dict) or not isinstance(q.get("text"), str) or not q["text"].strip():
        raise ValueError("question needs a sentence in text")
    q = dict(q)
    for k in ("option_a", "option_b"):
        q[k] = q[k].strip() if isinstance(q.get(k), str) else ""
    question = q["text"].strip()
    if len(question.split()) > QUESTION_MAX_WORDS:
        raise ValueError("question has more than %d words" % QUESTION_MAX_WORDS)
    if not question.endswith("?"):
        raise ValueError("question must end with a question mark")
    script = str(draft.get("script") or "").strip()
    if not draft.get("title") or not draft.get("tags"):
        raise ValueError("title and tags required")
    if fmt != "narrative":
        return _normalize_dialogue(draft, fmt, beats, openings, q, question)
    # The question appears exactly once, at the end: strip any copy the model left in the body.
    script = script.replace(question, "").strip()
    sentences = re.split(r"(?<=[.!?])\s+", script)
    if sentences and sentences[-1].endswith("?"):
        script = " ".join(sentences[:-1]).strip()
    composed = script + "\n\n" + question
    words = len(composed.split())
    if not V3_HARD_MIN_WORDS <= words <= V3_HARD_MAX_WORDS:
        raise ValueError("script has %d words, outside %d-%d" % (
            words, V3_HARD_MIN_WORDS, V3_HARD_MAX_WORDS))
    return _with_bg_queries(draft, {
        "title": str(draft["title"]),
        "hook": openings[0]["text"],
        "script": composed,
        "vn_commentary": "",
        "vn_reactions": "",
        "thumbnail_prompt": str(draft.get("thumbnail_prompt") or draft["title"]),
        "tags": list(draft["tags"]),
        "beats": beats,
        "opening_candidates": openings,
        "question": {"text": question, "option_a": q["option_a"], "option_b": q["option_b"]},
        "narrative_format": "narrative",
        "v3": True,
    })


def _with_bg_queries(draft: dict, result: dict) -> dict:
    """Attach valid per-beat stock search phrases; invalid/absent ones are dropped."""
    from processors.drama_bg_queries import extract_bg_queries
    queries = extract_bg_queries(draft)
    if queries:
        result["bg_queries"] = queries
    return result


class _QuestionInDialogue(ValueError):
    """The model wrote the take-a-side question inside the dialogue."""


QUESTION_REMINDER = ("\nLần trước bạn đã viết câu hỏi chọn phe BÊN TRONG dialogue. "
                     "KHÔNG được viết câu hỏi chọn phe trong dialogue; chỉ đưa vào trường question.\n")


def _question_in_dialogue(turns, question: str) -> bool:
    qnorm = _norm(question)
    return bool(qnorm) and any(qnorm in _norm(t["text"]) for t in turns)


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
    if _question_in_dialogue(turns, question):
        raise _QuestionInDialogue("take-a-side question must not be written inside the dialogue")
    # The closing question belongs to the narrator, not to a character: the turns stay
    # character lines only, and main_drama.build_narration reads `question` in the
    # narrator's voice after the last turn.
    script = "\n\n".join([t["text"] for t in turns] + [question])
    words = len(script.split())
    if not V3_HARD_MIN_WORDS <= words <= V3_HARD_MAX_WORDS:
        raise ValueError("dialogue has %d words, outside %d-%d" % (
            words, V3_HARD_MIN_WORDS, V3_HARD_MAX_WORDS))
    return _with_bg_queries(draft, {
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
        "question": {"text": question, "option_a": q["option_a"], "option_b": q["option_b"]},
        "narrative_format": fmt,
        "v3": True,
    })


def critique(result: dict, story_id=None) -> tuple[dict, int, list]:
    """One cheap critic call. Returns (scores, best_opening_index, fixes<=3)."""
    template = load_prompt("drama", "critic_v3", version="v3")
    prompt = render(template, DRAFT=json.dumps(
        {k: result[k] for k in ("beats", "opening_candidates", "script")}, ensure_ascii=False))
    reply = _call_model(prompt, config_drama.DRAMA_V3_CRITIC_MODEL,
                        config_drama.DRAMA_V3_CRITIC_MAX_TOKENS, "drama_critic_v3", story_id)
    scores = {}
    for k in SCORE_KEYS:
        v = reply.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 1 <= v <= 10:
            raise ValueError("critic score %r invalid: %r" % (k, v))
        scores[k] = float(v)
    idx = reply.get("best_opening_index", 0)
    idx = idx if isinstance(idx, int) and 0 <= idx < 3 else 0
    raw_fixes = reply.get("fixes")
    fixes = []
    if isinstance(raw_fixes, list):
        fixes = [str(f).strip() for f in raw_fixes if isinstance(f, str) and f.strip()][:3]
    return scores, idx, fixes


def _avg(scores: dict) -> float:
    return sum(scores.values()) / len(scores) if scores else 0.0


def _fix_notes(fixes: list) -> str:
    if not fixes:
        return ""
    lines = "\n".join("%d. %s" % (i + 1, f) for i, f in enumerate(fixes))
    return "\nSửa đúng theo các chỉ dẫn sau (nguyên văn):\n%s\n" % lines


def _write_once(story: dict, fix_notes: str = "", fmt: str = "narrative",
                first_draft: dict | None = None) -> dict:
    prompt = build_prompt(story, fix_notes, fmt, first_draft)
    draft = _call_model(prompt, config.SONNET_MODEL, config_drama.DRAMA_V3_MAX_TOKENS,
                        "drama_writer_v3", story.get("id"))
    try:
        return normalize_draft(draft, fmt)
    except _QuestionInDialogue:
        logger.info("Story %s: question inside dialogue, one rewrite", story.get("id"))
    prompt = build_prompt(story, (fix_notes or "") + QUESTION_REMINDER, fmt, first_draft)
    draft = _call_model(prompt, config.SONNET_MODEL, config_drama.DRAMA_V3_MAX_TOKENS,
                        "drama_writer_v3", story.get("id"))
    return normalize_draft(draft, fmt)


def write_story_v3(story: dict, fmt: str = "narrative") -> tuple[str, dict | None]:
    """Returns ('approved'|'needs_review', result) or ('retry', None). Never notifies.

    A structurally valid draft is approved after at most one critic-instruction-driven
    rewrite; the higher-average draft is kept. 'needs_review' only when a positive
    drop threshold is set and the kept draft's average is below it, or when the writer
    answered on every attempt without a valid script (refusal, prose, broken format):
    then the result is an error envelope with the raw reply. Anything else with no
    scored draft (API failure, a valid script the critic could not score) gives 'retry'.
    """
    notes = ""
    best = None  # (avg, result, scores, idx, fixes)
    fixes: list = []
    attempts = 2
    invalid_scripts = 0  # attempts where the writer answered but gave no valid script
    last_error = ""
    _LAST_REPLY[0] = ""
    for attempt in range(attempts):
        writer_done = False
        try:
            result = _write_once(story, notes, fmt, best[1] if best else None)
            writer_done = True
            scores, idx, new_fixes = critique(result, story.get("id"))
        except Exception as e:  # noqa: BLE001
            logger.warning("Story %s v3 attempt %d failed: %s", story.get("id"), attempt + 1, e)
            if isinstance(e, ValueError) and not writer_done:
                invalid_scripts += 1
                last_error = str(e)
            if attempt > 0 or best is not None:
                logger.warning("Story %s v3 rewrite rejected: %s", story.get("id"), e)
            if best is None:
                notes = "\nLần trước bị lỗi: %s. Sửa lại.\n" % e
            continue
        cand = (_avg(scores), result, scores, idx, new_fixes)
        if best is None:
            best = cand
            fixes = new_fixes
            notes = _fix_notes(new_fixes)
        elif cand[0] > best[0]:
            best = cand
        else:
            logger.warning("Story %s v3 rewrite rejected: average %.2f not higher than kept %.2f",
                           story.get("id"), cand[0], best[0])
        if attempt == 0 and not fixes and False:
            break
    if best is None:
        # Only when EVERY attempt ended with the writer answering without a valid script.
        # A valid script that could not be scored, or any API failure, stays pending.
        if invalid_scripts == attempts:
            logger.info("Story %s v3 never produced a valid script: needs_review", story.get("id"))
            return "needs_review", {
                "_rewrite_error": "model replied but no valid script: %s" % last_error,
                "_raw_reply": _LAST_REPLY[0][:RAW_REPLY_CHARS],
                "v3": True,
            }
        logger.info("Story %s v3 left pending after technical failure", story.get("id"))
        return "retry", None
    avg, result, scores, idx, kept_fixes = best
    result["hook"] = result["opening_candidates"][idx]["text"]
    result["narrative_format"] = fmt
    result["critic_scores"] = scores
    result["critic_fixes"] = kept_fixes
    threshold = config_drama.DRAMA_V3_DROP_THRESHOLD
    if threshold > 0 and avg < threshold:
        logger.info("Story %s v3 below drop threshold (%.2f<%.2f): needs_review",
                    story.get("id"), avg, threshold)
        return "needs_review", result
    return "approved", result
