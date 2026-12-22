from __future__ import annotations

"""
Drama Rewriter — Việt hoá story Reddit/VN-seed bằng Claude Sonnet (Phase 3
EPIC #3.2). Drama track xoay vòng kể chuyện, hội thoại và tranh luận;
nhân vật/bối cảnh chuyển hẳn sang Việt Nam, và thêm đoạn
"bình luận góc nhìn Việt" (≥20% thời lượng) — giá trị chuyển đổi (transformative)
không có trong bản gốc.
"""

import fcntl
import json
import logging
import re
import time
from typing import NamedTuple

import anthropic

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import claude_compat
import config
from processors.prompt_loader import load_prompt, render
from processors.ai_usage import log_token_usage
from storage.stories import get_pending, get_by_status, get_ranked, update_status, get_story
from storage.drama_narratives import select_narrative, save_narrative
from video.text_preprocessor import strip_nonspeech_artifacts

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 3
# How much of the model's actual reply to keep in the needs_review DB payload
# when parsing fails (issue #82). Kept bounded so a runaway reply can't bloat
# the row. The FULL reply is still emitted to logs (DEBUG per attempt, and in
# the final error) so operators can see exactly what Sonnet returned without
# re-running — issue #84 flagged that the old `[:200]` snippet hid the cause.
_RESPONSE_SNIPPET_CHARS = 600

# Assistant-turn prefill: we seed the assistant reply with a single "{" so the
# model is forced to continue from an open JSON object (issue #84 root cause).
# The prompt already says "reply with JSON only", but Sonnet occasionally still
# emits a prose preamble ("Đây là kịch bản...") or wraps the JSON in commentary
# — a 200-token HTTP-200 reply that carries no parseable object, so all 3
# retries fail identically and the story yields 0 video. Prefilling makes a
# preamble structurally impossible: the first token the model can emit is the
# JSON body. Models up to 4.5 accept it; Claude 5.x reject a prefilled turn
# with HTTP 400, so _rewrite_messages sends it only where the model takes it
# (on 5.x the parser's preamble/fence handling carries it). The "{" is NOT echoed back in
# the response content, so we prepend it before parsing (see rewrite_story).
# It composes with the #82 truncation handling untouched: a reply cut off at
# max_tokens still lacks its closing brace, so _extract_json raises and the
# ×1.5 escalation kicks in exactly as before.
_JSON_PREFILL = "{"



def _rewrite_messages(prompt: str, model: str) -> list[dict]:
    """The request's messages: the prompt, then the "{" prefill where the model takes one.

    Claude 5.x returns HTTP 400 for a prefilled assistant turn, so on those models
    the request ends with the user turn. _extract_rewrite_json already parses a
    complete object, behind a preamble or a fence, so the reply still parses; a
    reply with no object at all is retried and then sent for review as before.
    """
    messages = [{"role": "user", "content": prompt}]
    if claude_compat.supports_prefill(model):
        # Prefill "{" — forces a pure-JSON continuation (issue #84).
        messages.append({"role": "assistant", "content": _JSON_PREFILL})
    return messages


_REQUIRED_FIELDS = ("title", "hook", "script", "vn_commentary", "thumbnail_prompt", "tags")

# Heuristic guard against the 2 failure modes called out in
# phase-3-detailed.md's risk section: half-Western character names (e.g.
# "Linh Smith") and US-culture details leaking into a story meant to be set
# entirely in Vietnam.
_FOREIGN_CULTURE_TERMS = ("mall", "prom", "thanksgiving", "dollar", "dollars", "usd")
_FOREIGN_CULTURE_SYMBOLS = ("$",)
_WESTERN_NAME_FRAGMENTS = (
    "smith", "johnson", "williams", "brown", "jones", "miller", "davis",
    "john", "mike", "michael", "sarah", "jessica", "james", "robert",
    "david", "mary", "jennifer", "linda", "susan", "karen",
)


def _script_length_verdict(word_count: int) -> tuple[str | None, str | None]:
    """Classify a script's word count against the two validation bands (issue #86).

    Pure function. Returns ``(blocking_issue, soft_note)`` where at most one is
    non-None:
    - ``blocking_issue``: below ``HARD_MIN`` or above ``HARD_MAX`` — a truncated
      stub or runaway/looping output. The caller rejects it to 'needs_review'.
    - ``soft_note``: inside the accept range but outside the ideal ``SOFT`` band.
      The caller still approves (it's a complete, real script) but logs the note
      so a persistently-short model is visible for prompt/threshold tuning.
    - both None: inside the ideal band.

    Reading the bounds from ``config`` (not module constants) keeps them
    env-overridable, matching DRAMA_REWRITER_MAX_TOKENS / DRAMA_SCORE_THRESHOLD.
    """
    hard_min = config.DRAMA_SCRIPT_HARD_MIN_WORDS
    hard_max = config.DRAMA_SCRIPT_HARD_MAX_WORDS
    soft_min = config.DRAMA_SCRIPT_SOFT_MIN_WORDS
    soft_max = config.DRAMA_SCRIPT_SOFT_MAX_WORDS

    if word_count < hard_min:
        return (
            f"script word count {word_count} below hard minimum {hard_min} "
            f"(likely a truncated/stub script, not a full story)",
            None,
        )
    if word_count > hard_max:
        return (
            f"script word count {word_count} above hard maximum {hard_max} "
            f"(likely runaway/looping output)",
            None,
        )
    if not (soft_min <= word_count <= soft_max):
        return (
            None,
            f"script word count {word_count} outside ideal {soft_min}-{soft_max} "
            f"but within accepted {hard_min}-{hard_max} — approving",
        )
    return (None, None)


def _hook_length_verdict(word_count: int) -> tuple[str | None, str | None]:
    """Classify a hook's word count — two bands, same design as the script check.

    Issue #99: the old single hard threshold (25 words) blocked a hook that ran
    ONE word over, sending an otherwise complete rewrite to 'needs_review' —
    which for stories is a dead end (no review UI; rewrite_all_scored skips
    them). A real 3-second hook is one short punchy line, and length is the
    cheap proxy we have for that — but "slightly long" and "a paragraph" are
    different failures:
    - <= SOFT_MAX: ideal → (None, None)
    - (SOFT_MAX, HARD_MAX]: still a hook, just wordy → soft note, approve
    - > HARD_MAX: a paragraph, structure went wrong → blocking
    """
    soft_max = config.DRAMA_HOOK_SOFT_MAX_WORDS
    hard_max = config.DRAMA_HOOK_HARD_MAX_WORDS

    if word_count > hard_max:
        return (
            f"hook has {word_count} words — a paragraph, not a ~3s line "
            f"(hard max {hard_max})",
            None,
        )
    if word_count > soft_max:
        return (
            None,
            f"hook has {word_count} words, over the ideal ~3s length "
            f"({soft_max}) but within accepted ({hard_max}) — approving",
        )
    return (None, None)


def validate_rewrite_verdict(result: dict) -> tuple[list[str], list[str]]:
    """Two-tier heuristic quality gate for a rewriter JSON result (issue #99).

    Pure function, no network — returns ``(blocking_issues, soft_notes)``:
    - ``blocking_issues``: the rewrite is broken/unusable → 'needs_review'
      (missing fields, script outside the accepted band, commentary too short,
      Western names / US-culture terms leaking through, bad tags, hook so long
      it's a paragraph).
    - ``soft_notes``: imperfect but production-worthy → the caller still
      approves and logs these for prompt/threshold tuning (script short/long
      of the ideal band, hook slightly over the ideal length).

    Checked (per phase-3-detailed.md EPIC #3.2 "Validation post-rewrite"):
    - all required fields present and non-empty
    - `script` word count within the accepted band [HARD_MIN, HARD_MAX]
      (issue #86: the ideal is [SOFT_MIN, SOFT_MAX], but a script merely
      short/long of ideal is accepted, not blocked; bands live in config —
      recalibrated for the 2-3 minute short target)
    - `vn_commentary` >= config.DRAMA_COMMENTARY_MIN_WORDS
    - `hook` is a short punchy line, not a paragraph (issue #99: two-band —
      slightly-long approves with a note, only a paragraph blocks)
    - no common Western name fragments / US-culture terms leaking through
      (scanned across title/script/vn_commentary AND the optional vn_reactions)
    - `tags` is a non-empty list

    `vn_reactions` (the localized community-reactions beat, issue #92 follow-up)
    is OPTIONAL — only stories carrying comments have it — so its absence never
    blocks; when present it's held to the same localization rules.
    """
    issues: list[str] = []
    notes: list[str] = []
    missing = [k for k in _REQUIRED_FIELDS if not result.get(k)]
    if missing:
        issues.append(f"missing/empty field(s): {missing}")
        return issues, notes  # other checks need these fields to make sense

    for key in ("title", "hook", "script", "vn_commentary", "thumbnail_prompt", "vn_reactions"):
        if result.get(key) is not None and not isinstance(result[key], str):
            issues.append(f"{key} must be text")
    if issues:
        return issues, notes

    script = result["script"]
    dialogue = parse_dialogue(result)
    issues.extend(dialogue_issues(result, dialogue))
    if "dialogue" in result:
        issues.extend(dialogue_gender_issues(dialogue))
    if dialogue:
        script = " ".join(turn["text"] for turn in dialogue)
    blocking, soft = _script_length_verdict(len(script.split()))
    if blocking:
        issues.append(blocking)
    if soft:
        notes.append(soft)

    blocking, soft = _hook_length_verdict(len(result["hook"].split()))
    if blocking:
        issues.append(blocking)
    if soft:
        notes.append(soft)

    commentary_count = len(result["vn_commentary"].split())
    if commentary_count < config.DRAMA_COMMENTARY_MIN_WORDS:
        issues.append(
            f"vn_commentary only {commentary_count} words "
            f"(need >= {config.DRAMA_COMMENTARY_MIN_WORDS})"
        )

    # vn_reactions is OPTIONAL (only stories carrying comments have it), so it's
    # not a required field — but when present it must obey the same localization
    # rules (no Western names / US-culture terms / raw YTA-NTA verdicts leaking).
    reactions = result.get("vn_reactions") or ""
    combined = f"{result['title']} {script} {result['vn_commentary']} {reactions}".lower()

    if dialogue:
        names = " ".join(turn["display_name"] for turn in dialogue)
        combined = f"{combined} {names.lower()} {result['script'].lower()}"

    for term in _FOREIGN_CULTURE_TERMS + _WESTERN_NAME_FRAGMENTS:
        if re.search(rf"\b{re.escape(term)}\b", combined):
            issues.append(f"contains disallowed term: {term!r}")

    for sym in _FOREIGN_CULTURE_SYMBOLS:
        if sym in combined:
            issues.append(f"contains disallowed symbol: {sym!r}")

    if not isinstance(result.get("tags"), list) or not result["tags"]:
        issues.append("tags must be a non-empty list")

    return issues, notes


def normalize_gender(value) -> str | None:
    """Map a free-form gender label to 'F'/'M' (None when unknown/missing)."""
    g = str(value or "").strip().lower()
    if g in ("f", "female", "nu", "nữ", "woman", "girl"):
        return "F"
    if g in ("m", "male", "nam", "man", "boy"):
        return "M"
    return None


def parse_dialogue(result: dict) -> list[dict] | None:
    """Return normalized dialogue turns [{speaker, display_name, text[, gender]}] or None.

    Backward compatible: stories without a `dialogue` field return None.
    Invalid turns (missing fields) are dropped. The optional per-turn `gender`
    (issue #184) is kept as 'F'/'M' so voice selection can follow the gender
    mix of the two characters; old stories without it simply omit the key.
    """
    raw = result.get("dialogue") if isinstance(result, dict) else None
    if not isinstance(raw, list):
        return None
    turns = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        fields = [t.get(key) for key in ("speaker", "display_name", "text")]
        if not all(isinstance(field, str) for field in fields):
            continue
        speaker, name, text = (field.strip() for field in fields)
        speaker = speaker.upper()
        text = strip_nonspeech_artifacts(text)
        if speaker and name and text:
            turn = {"speaker": speaker, "display_name": name, "text": text}
            gender = normalize_gender(t.get("gender"))
            if gender:
                turn["gender"] = gender
            turns.append(turn)
    return turns or None


def dialogue_gender_issues(turns: list[dict] | None) -> list[str]:
    """Blocking issues for NEW rewrites: every speaker needs one gender (F/M).

    Voice assignment (issue #184) picks voices from the gender mix, so a fresh
    dialogue must state each character's gender. Only the rewrite gate calls
    this; the render path still accepts older stories without gender (they
    keep the legacy A=female/B=male voices).
    """
    if not turns:
        return []
    issues = []
    by_speaker: dict[str, set] = {}
    for t in turns:
        by_speaker.setdefault(t["speaker"], set()).add(t.get("gender"))
    for speaker in sorted(by_speaker):
        genders = by_speaker[speaker]
        if None in genders:
            issues.append(f"dialogue speaker {speaker} is missing gender (nam/nữ)")
        elif len(genders) > 1:
            issues.append(f"dialogue speaker {speaker} has inconsistent gender")
    return issues


def validate_dialogue(turns: list[dict] | None, fmt: str = "conversation") -> list[str]:
    """Blocking issues for a dialogue: min turns, two speakers, alternation."""
    if not turns:
        return ["dialogue missing/empty"]
    issues = []
    min_turns = config.DRAMA_DIALOGUE_MIN_TURNS.get(fmt, 6)
    if len(turns) < min_turns:
        issues.append(f"dialogue has {len(turns)} turns (need >= {min_turns})")
    speakers = {t["speaker"] for t in turns}
    if speakers != {"A", "B"}:
        issues.append("dialogue requires exactly speakers A and B")
    if any(a["speaker"] == b["speaker"] for a, b in zip(turns, turns[1:])):
        issues.append("dialogue speakers must alternate")
    names = {(turn["speaker"], turn["display_name"]) for turn in turns}
    if len(names) != 2 or len({name for _, name in names}) != 2:
        issues.append("each speaker needs one consistent, distinct display name")
    if fmt == "debate":
        for s in speakers:
            if sum(1 for t in turns if t["speaker"] == s) < 3:
                issues.append(f"debate speaker {s} has < 3 turns")
    return issues


def dialogue_issues(result: dict, turns: list[dict] | None) -> list[str]:
    """Validate structured output while allowing legacy prose-only scripts."""
    if "dialogue" not in result:
        return []
    fmt = result.get("narrative_format") or result.get("format") or "conversation"
    raw = result["dialogue"]
    if turns and len(turns) != len(raw):
        return ["dialogue contains a malformed turn"]
    return validate_dialogue(turns, fmt)


def validate_rewrite(result: dict) -> list[str]:
    """Blocking issues only — thin wrapper kept for existing callers/tests.

    See `validate_rewrite_verdict` for the two-tier version (blocking vs. soft
    notes); an empty return here means the rewrite is approvable.
    """
    issues, _notes = validate_rewrite_verdict(result)
    return issues


class _RewriteParseError(Exception):
    """The model replied, but the reply held no usable rewrite JSON.

    Distinct from anthropic.APIError (never reached the model) — this means we
    DID get text back but couldn't turn it into a dict, so the caller looks at
    the reply's ``stop_reason`` to tell truncation from a refusal/off-format
    answer.
    """


def _reply_text(message) -> str:
    """Return the reply's text, stripped ('' if none); thinking blocks are skipped.

    Sturdier than ``message.content[0].text``: a leading non-text block or an
    empty ``content`` list (possible when a reply is truncated to nothing)
    would otherwise raise IndexError/AttributeError instead of failing as a
    plain parse error.
    """
    return claude_compat.reply_text(message)


def _extract_json(text: str) -> dict:
    """Pull the rewrite JSON object out of a model reply.

    Handles raw JSON, ```json``-fenced JSON, and JSON trailed by prose. Raises
    ``_RewriteParseError`` when there is no complete object — notably a reply
    truncated before its closing brace (issue #82), which the caller then
    attributes to ``stop_reason == 'max_tokens'``.
    """
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass  # greedy match may have swept up unbalanced trailing prose
    start = text.find("{")
    if start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    raise _RewriteParseError("no complete JSON object in reply")


def _looks_like_member_continuation(reply: str) -> bool:
    """True if reply starts with a JSON member ``"key": ...`` (brace dropped).

    Requires a complete quoted key followed by ``:`` outside the quotes, so a
    quoted prose lead-in (``"Đây là JSON:" {...}``) is not mistaken for one.
    """
    text = reply.strip()
    if not text.startswith('"'):
        return False
    try:
        key, end = json.JSONDecoder().raw_decode(text)
    except json.JSONDecodeError:
        return False
    if not isinstance(key, str):
        return False
    return text[end:].lstrip().startswith(":")


def _extract_rewrite_json(reply: str) -> dict:
    """Parse the rewrite object from a (possibly prefill-continued) reply.

    We seed the assistant turn with ``{`` (see ``_JSON_PREFILL`` /
    ``rewrite_story``); the API does not echo that prefill back, so the honored
    case is a reply that is the JSON *body* with no leading brace (e.g.
    ``"title": ...}``). But the prefill isn't guaranteed to be honored — a reply
    may still arrive as a complete object, possibly behind a prose preamble or a
    ```json fence, which ``_extract_json`` already handles.

    So try the reply as-is first (covers the prefill-ignored / full-object
    cases), then fall back to prepending the ``{`` (the honored-prefill case).
    Prepending unconditionally would corrupt a full-object-behind-a-prefix reply
    — the synthetic ``{`` makes ``raw_decode`` start on invalid input — which
    reintroduces the issue #84 failure in that very fallback path.
    """
    if _looks_like_member_continuation(reply):
        # Honored prefill: the body lost its opening brace. Restore the full
        # object FIRST — _extract_json on the bare body would raw_decode a
        # nested dict (e.g. one dialogue turn) and drop every other field.
        return _extract_json(_JSON_PREFILL + reply.strip())
    try:
        return _extract_json(reply)
    except _RewriteParseError:
        if reply.startswith(_JSON_PREFILL):
            raise  # already brace-led; prepending would only double it
        return _extract_json(_JSON_PREFILL + reply)


def _handle_unparseable(story_id: int, got_reply: bool, stop_reason,
                        snippet: str, parsed_fields=None) -> None:
    """Decide what to do with a story that never yielded a valid rewrite.

    - No model reply at all (transient API/rate errors): leave the story
      untouched and return None so a later run retries it.
    - Model replied but we never got valid JSON (truncation that survived
      escalation, a refusal, or persistent prose): mark it 'needs_review' with
      the raw reply saved + a Telegram alert, rather than silently re-burning
      Sonnet tokens on the same poison story every single day.
    """
    if not got_reply:
        logger.error(
            "Failed to rewrite story %d after %d attempts (no usable model reply)",
            story_id, _MAX_ATTEMPTS,
        )
        return None

    if parsed_fields is not None:
        if stop_reason == "max_tokens":
            reason = (f"reply truncated at max_tokens: parsed object missing "
                      f"required field(s); parsed fields: {parsed_fields}")
        else:
            reason = (f"parsed object missing required field(s) "
                      f"(stop_reason={stop_reason}); parsed fields: {parsed_fields}")
    elif stop_reason == "max_tokens":
        reason = ("model output kept hitting max_tokens (script too long or "
                  "model looping) — reply truncated before valid JSON")
    else:
        reason = (f"model reply was not valid JSON (stop_reason={stop_reason}) "
                  f"— likely a refusal or off-format answer")
    logger.error(
        "Failed to rewrite story %d after %d attempts: %s. Reply: %r",
        story_id, _MAX_ATTEMPTS, reason, snippet,
    )
    envelope = json.dumps(
        {"_rewrite_error": reason, "_stop_reason": stop_reason, "_raw_reply": snippet,
         "_parsed_fields": parsed_fields},
        ensure_ascii=False,
    )
    update_status(story_id, "needs_review", rewritten_content=envelope)
    _alert_validation_failure(story_id, [reason])
    return None


def rewrite_story(story_id: int, force_format: str | None = None) -> dict | None:
    """Rewrite and save one story, preserving the persistent narrative rotation."""
    # Serialize selection + draft persistence across manual/cron runs without
    # holding a SQLite write transaction open during the model request.
    os.makedirs(os.path.dirname(config.DB_PATH), exist_ok=True)
    with open(os.path.realpath(config.DB_PATH) + ".drama-rewriter.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("Drama rewriter already running; defer story %d", story_id)
            return None
        try:
            return _rewrite_story(story_id, force_format)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _rewrite_story(story_id: int, force_format: str | None = None) -> dict | None:
    """Rewrite one story into a Vietnamese script via Claude Sonnet.

    On success, stores the JSON result in `stories.rewritten_content` and
    sets status:
    - 'approved' — passed validate_rewrite(), ready for production (Phase 4).
    - 'needs_review' — failed validate_rewrite(); the (still-saved) output
      needs a human look. A Telegram alert is sent with the specific issues.

    On failure: a story the model never answered for is left untouched (returns
    None) so a later run retries it; a story the model answered but never
    parsed into valid JSON is flagged 'needs_review' (also returns None) — see
    `_handle_unparseable`.
    """
    story = get_story(story_id)
    if not story:
        logger.error("Story %d not found", story_id)
        return None

    import config_drama
    assignment = select_narrative(story)
    if assignment and force_format and "_assigned" not in assignment:
        meta = story.get("metadata")
        already = isinstance(meta, dict) and "drama_youtube_narrative" in meta
        if not already:
            assignment = {"sequence": assignment["sequence"], "format": force_format}
    if config_drama.DRAMA_CATEGORY_PLAN_ENABLED:
        # Per-story style from the scorer's hint replaces the rotation. A story
        # that already carries an assigned format keeps it (save_narrative
        # refuses to change an assignment).
        from processors.drama_categories import style_hint
        meta = story.get("metadata")
        already = isinstance(meta, dict) and "drama_youtube_narrative" in meta
        if assignment and not already:
            assignment = {"sequence": assignment["sequence"],
                          "format": style_hint(story)}
    narrative_format = assignment["format"] if assignment else "narrative"
    if config_drama.DRAMA_CATEGORY_PLAN_ENABLED and not assignment:
        from processors.drama_categories import style_hint
        narrative_format = style_hint(story)
    if config_drama.DRAMA_MULTIPART_ENABLED and force_format not in config.DRAMA_DIALOGUE_FORMATS:
        from processors import drama_writer_v3
        total_parts = drama_writer_v3.multipart_count(story)
        if total_parts > 1:
            # Multi-part stories are always told as narrative: no rotation slot is
            # consumed. Any invalid part fails the whole story; nothing partial is saved.
            status, v3_result = drama_writer_v3.write_story_multipart(story, total_parts)
            if status == "retry":
                return None
            if status == "needs_review":
                update_status(story_id, "needs_review",
                              rewritten_content=json.dumps(v3_result, ensure_ascii=False))
                return None
            if status != "approved":
                return None
            update_status(story_id, "approved",
                          rewritten_content=json.dumps(v3_result, ensure_ascii=False))
            return v3_result
    if config_drama.DRAMA_V3_ENABLED:
        from processors import drama_writer_v3
        if narrative_format == "narrative":
            status, v3_result = drama_writer_v3.write_story_v3(story)
        else:
            status, v3_result = drama_writer_v3.write_story_v3(story, narrative_format)
        if status == "retry":
            return None  # technical failure: stays pending for a later run
        if status == "needs_review":
            # Below the optional drop threshold: keep for review, never permanently reject.
            update_status(story_id, "needs_review",
                          rewritten_content=json.dumps(v3_result, ensure_ascii=False))
            return None
        if status != "approved":
            return None
        if assignment:
            v3_result["narrative_format"] = narrative_format
            v3_result["narrative_sequence"] = assignment["sequence"]
            save_narrative(story_id, "approved", v3_result, assignment)
        else:
            update_status(story_id, "approved",
                          rewritten_content=json.dumps(v3_result, ensure_ascii=False))
        return v3_result
    logger.info("Story %d narrative format: %s (sequence=%s)", story_id,
                narrative_format, assignment["sequence"] if assignment else None)
    raw_content = (story["raw_content"] or "")[:4000]
    structured = narrative_format in config.DRAMA_DIALOGUE_FORMATS
    if structured:
        try:
            saved = json.loads(story.get("rewritten_content") or "null")
        except (json.JSONDecodeError, TypeError):
            saved = None
        turns = parse_dialogue(saved)
        if turns and not dialogue_issues(saved, turns):
            return saved
        template = load_prompt("drama", f"narrative_{narrative_format}", version="v2")
        prompt = render(template, RAW_CONTENT=raw_content)
    else:
        template = load_prompt("drama", "rewriter",
                               version=config.DRAMA_REWRITER_PROMPT_VERSION)
        instructions = load_prompt("drama", "narrative_narrative", version="v1")
        prompt = render(template, NARRATIVE_INSTRUCTIONS=instructions,
                        RAW_CONTENT=raw_content)

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    result = None
    max_tokens = config.DRAMA_REWRITER_MAX_TOKENS
    got_reply = False       # did the model ever answer? (transient error vs. bad content)
    last_stop_reason = None
    last_snippet = ""
    last_parsed_fields = None
    hook_retried = False

    for attempt in range(_MAX_ATTEMPTS):
        try:
            message = client.messages.create(
                model=config.SONNET_MODEL,
                **claude_compat.request_options(config.SONNET_MODEL),
                max_tokens=max_tokens,
                messages=_rewrite_messages(prompt, config.SONNET_MODEL),
            )
            log_token_usage("drama_rewriter", story_id, message)
            got_reply = True
            last_stop_reason = getattr(message, "stop_reason", None)
            # Log/save the RAW reply (what the model actually returned), not a
            # reconstructed variant — that's the truthful record for debugging.
            raw_reply = _reply_text(message)
            last_snippet = raw_reply[:_RESPONSE_SNIPPET_CHARS]
            # Full reply at DEBUG so the actual model output is recoverable
            # without a re-run (issue #84 #3). Kept off the default INFO path so
            # a healthy 800-1200 word script doesn't spam the log every run.
            logger.debug(
                "Story %d attempt %d/%d raw reply (stop_reason=%s): %r",
                story_id, attempt + 1, _MAX_ATTEMPTS, last_stop_reason, raw_reply,
            )
            # Reconstruct the "{" the prefill dropped, but only as a fallback so
            # a full object behind a prefix still parses (see _extract_rewrite_json).
            result = _extract_rewrite_json(raw_reply)
            missing = [k for k in _REQUIRED_FIELDS if not result.get(k)]
            if missing:
                last_parsed_fields = sorted(k for k in result if result.get(k))
                result = None
                raise _RewriteParseError(f"missing required field(s): {missing}")
            last_parsed_fields = None
            hook_words = len(str(result.get("hook", "")).split())
            if (hook_words > config.DRAMA_HOOK_HARD_MAX_WORDS
                    and not hook_retried and attempt < _MAX_ATTEMPTS - 1):
                hook_retried = True
                logger.warning("Story %d hook has %d words > hard max; regenerating once",
                               story_id, hook_words)
                result = None
                continue
            if hook_retried and hook_words > config.DRAMA_HOOK_HARD_MAX_WORDS:
                result["_hook_retried"] = True
            break
        except _RewriteParseError as e:
            if last_stop_reason == "max_tokens" and last_parsed_fields is not None:
                boosted = int(max_tokens * 1.5)
                logger.warning(
                    "Attempt %d/%d: story %d reply truncated at max_tokens=%d with "
                    "missing fields (parsed: %s); raising to %d",
                    attempt + 1, _MAX_ATTEMPTS, story_id, max_tokens,
                    last_parsed_fields, boosted,
                )
                max_tokens = boosted
            elif last_stop_reason == "max_tokens":
                # Truncated mid-JSON: the reply was cut off before its closing
                # brace. Retrying at the same size just truncates identically
                # (the exact 3x-identical-failure of issue #82), so escalate
                # the ceiling before the next attempt.
                boosted = int(max_tokens * 1.5)
                logger.warning(
                    "Attempt %d/%d: rewrite for story %d truncated at max_tokens=%d; "
                    "raising to %d and retrying. Reply: %r",
                    attempt + 1, _MAX_ATTEMPTS, story_id, max_tokens, boosted,
                    last_snippet,
                )
                max_tokens = boosted
            else:
                logger.warning(
                    "Attempt %d/%d: failed to parse rewrite for story %d "
                    "(stop_reason=%s): %s. Reply: %r",
                    attempt + 1, _MAX_ATTEMPTS, story_id, last_stop_reason, e,
                    last_snippet,
                )
            continue
        except anthropic.RateLimitError:
            wait = 2 ** (attempt + 1)
            logger.warning("Rate limited rewriting story %d, waiting %ds", story_id, wait)
            time.sleep(wait)
            continue
        except anthropic.APIError as e:
            logger.error("API error rewriting story %d: %s", story_id, e)
            return None

    if result is None:
        return _handle_unparseable(story_id, got_reply, last_stop_reason, last_snippet,
                                   last_parsed_fields)

    hook_was_retried = result.pop("_hook_retried", False)
    if assignment:
        result["narrative_format"] = narrative_format
        result["narrative_sequence"] = assignment["sequence"]
    if structured:
        # Persist the distinction between invalid new output and legacy prose.
        result.setdefault("dialogue", None)
    else:
        result.pop("dialogue", None)
    issues, soft_notes = validate_rewrite_verdict(result)
    if hook_was_retried:
        issues = [i + " (đã thử lại 1 lần, hook vẫn quá dài)" if i.startswith("hook has") else i
                  for i in issues]
    status = "needs_review" if issues else "approved"
    if assignment:
        save_narrative(story_id, status, result, assignment)
    else:
        update_status(story_id, status,
                      rewritten_content=json.dumps(result, ensure_ascii=False))

    if issues:
        logger.warning("Story %d rewrite failed validation: %s", story_id, issues)
        _alert_validation_failure(story_id, issues)
    else:
        # Passed the gate. Soft notes (script short/long of ideal, hook a bit
        # wordy) don't block — but a model that keeps landing here is a signal
        # to tune the prompt or thresholds (issues #86/#99). Log only, no
        # Telegram: alerts are for stories needing a human, notes are not.
        for note in soft_notes:
            logger.info("Story %d approved with note: %s", story_id, note)
        logger.info("Story %d rewritten and validated OK", story_id)

    return result


def _alert_validation_failure(story_id: int, issues: list[str]) -> None:
    """Best-effort Telegram alert — a notifier hiccup must not crash the batch.

    rewrite_all_scored() loops over stories; letting a failed alert raise here
    would abort every remaining story, so swallow and log instead.
    """
    lines = "\n".join(f"  • {i}" for i in issues)
    try:
        from notifier.telegram_bot import send_alert
        send_alert(f"⚠️ Story #{story_id} rewrite cần review thủ công:\n{lines}")
    except Exception as e:  # noqa: BLE001 — notifier is non-critical
        logger.warning("Failed to send review alert for story %d: %s", story_id, e)


class RewriteCounts(NamedTuple):
    parsed: int
    approved: int
    needs_review: int


def rewrite_all_scored_detailed(limit: int = 10) -> RewriteCounts:
    """Count parser results separately from saved review outcomes."""
    candidates = [
        s for s in get_ranked("pending", "drama")
        if s.get("quality_score") is not None and not s.get("rewritten_content")
    ][:limit]
    parsed = approved = needs_review = 0
    for story in candidates:
        if rewrite_story(story["id"]) is not None:
            parsed += 1
        saved = get_story(story["id"]) or {}
        approved += saved.get("status") == "approved"
        needs_review += saved.get("status") == "needs_review"
    logger.info(
        "Drama rewrites: %d approved, %d needs review out of %d candidates",
        approved, needs_review, len(candidates),
    )
    return RewriteCounts(parsed, approved, needs_review)


def _single_part(story: dict) -> bool:
    """True when the story would be written as one part (dialogue-capable)."""
    from processors import drama_writer_v3
    return drama_writer_v3.multipart_count(story) <= 1


def rewrite_for_stock(limit: int = 10, max_retries: int = 3) -> dict:
    """Stock-driven generation: no narrative while stock exists; dialogue
    formats only when stock < 4, at most 1 per format, retry up to max_retries."""
    from storage.stories import count_approved_unused_by_format
    stock = count_approved_unused_by_format("drama")
    wanted = []
    if stock.get("narrative", 0) < 1:
        wanted.append("narrative")
    for fmt in ("conversation", "debate"):
        if stock.get(fmt, 0) < 4:
            wanted.append(fmt)
    attempts = {f: 0 for f in ("narrative", "conversation", "debate")}
    generated = dict.fromkeys(attempts, 0)
    used: set[int] = set()
    for fmt in wanted:
        candidates = [
            s for s in get_ranked("pending", "drama")
            if s.get("quality_score") is not None
            and not s.get("rewritten_content") and s["id"] not in used
            and (fmt == "narrative" or _single_part(s))
        ][:limit]
        if not candidates:
            continue
        story = candidates[0]
        used.add(story["id"])
        for _ in range(max_retries):
            attempts[fmt] += 1
            try:
                result = rewrite_story(story["id"], force_format=fmt)
            except Exception as e:  # noqa: BLE001
                logger.warning("Rewrite %s story %d failed: %s", fmt, story["id"], e)
                result = None
            if result is not None:
                generated[fmt] += 1
                break
        else:
            logger.error("Giving up %s story %d after %d attempts",
                         fmt, story["id"], max_retries)
    saved = {"approved": 0, "needs_review": 0}
    for sid in used:
        st = (get_story(sid) or {}).get("status")
        if st in saved:
            saved[st] += 1
    return {"attempts": attempts, "generated": generated,
            "approved": saved["approved"], "needs_review": saved["needs_review"]}


def rewrite_for_category_stock(max_retries: int = 3) -> dict:
    """Category-stock generation (part B): for each category in the weekly plan,
    if fewer than DRAMA_CATEGORY_STOCK_MIN written-but-unproduced scripts exist,
    write ONE more — the top-scored passing unwritten story of that category.
    Nothing is written (no model call) when every category has enough stock."""
    from processors import drama_categories as cats
    import config_drama
    approved = get_by_status("approved", limit=None, track="drama")
    stock = cats.stock_by_category(approved)
    ranked_pending = [
        s for s in get_ranked("pending", "drama")
        if s.get("quality_score") is not None and not s.get("rewritten_content")
    ]
    attempts: dict[str, int] = {}
    generated: dict[str, int] = {}
    written: dict[str, int] = {}
    used: set[int] = set()
    for cat in cats.scheduled_categories():
        if stock.get(cat, 0) >= config_drama.DRAMA_CATEGORY_STOCK_MIN:
            continue
        story = next((s for s in ranked_pending
                      if cats.story_category(s) == cat and s["id"] not in used), None)
        if story is None:
            continue
        used.add(story["id"])
        written[cat] = story["id"]
        attempts[cat] = 0
        generated[cat] = 0
        for _ in range(max_retries):
            attempts[cat] += 1
            try:
                result = rewrite_story(story["id"])
            except Exception as e:  # noqa: BLE001
                logger.warning("Rewrite %s story %d failed: %s", cat, story["id"], e)
                result = None
            if result is not None:
                generated[cat] += 1
                break
        else:
            logger.error("Giving up %s story %d after %d attempts",
                         cat, story["id"], max_retries)
    saved = {"approved": 0, "needs_review": 0}
    for sid in used:
        st = (get_story(sid) or {}).get("status")
        if st in saved:
            saved[st] += 1
    return {"attempts": attempts, "generated": generated, "written": written,
            "approved": saved["approved"], "needs_review": saved["needs_review"]}


def rewrite_all_scored(limit: int = 10) -> int:
    """Rewrite scored stories and return the legacy count of parsed replies."""
    return rewrite_all_scored_detailed(limit).parsed


def revalidate_needs_review(limit: int | None = None) -> int:
    """Re-validate 'needs_review' drama stories against the CURRENT thresholds.

    Recovery path for issue #99: a story hard-blocked by a validation rule that
    was later relaxed (e.g. story 574's 26-word hook under the old 25-word hard
    limit) has no other way out — there is no story review UI, and
    rewrite_all_scored deliberately skips 'needs_review'. This re-runs
    `validate_rewrite_verdict` over the ALREADY-SAVED rewrite (zero AI calls,
    zero cost) and approves stories that now pass; still-blocked stories are
    left untouched, and unparseable-reply error envelopes (`_rewrite_error`,
    see _handle_unparseable) are skipped — they hold no rewrite to validate.

    Sweeps ALL stuck stories by default (Codex review, PR #100): get_by_status
    sorts newest-first, so any fixed page size would forever hide older rows
    behind still-blocked newer ones once the backlog exceeds it. A one-shot
    manual command over a small SQLite table doesn't need paging.

    Run manually after a threshold change: `python -m processors.drama_rewriter
    --revalidate`. Returns the number of stories approved.
    """
    stuck = get_by_status("needs_review", limit=limit, track="drama")
    recovered = 0
    for story in stuck:
        raw = story.get("rewritten_content")
        if not raw:
            continue
        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(result, dict) or "_rewrite_error" in result:
            continue
        issues, soft_notes = validate_rewrite_verdict(result)
        if issues:
            logger.info("Story %d still blocked: %s", story["id"], issues)
            continue
        for note in soft_notes:
            logger.info("Story %d approved with note: %s", story["id"], note)
        update_status(story["id"], "approved")
        logger.info("Story %d re-validated OK — approved", story["id"])
        recovered += 1
    logger.info(
        "Re-validated %d needs_review drama stories, approved %d",
        len(stuck), recovered,
    )
    return recovered


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if "--revalidate" in sys.argv:
        revalidate_needs_review()
    else:
        rewrite_all_scored()
