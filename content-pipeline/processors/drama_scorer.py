from __future__ import annotations

"""
Drama Rubric Scorer — chấm story Drama theo 6 tiêu chí bằng Claude Haiku
(Phase 3 EPIC #3.1).

Tiêu chí: HOOK_3S, STAKES, TWIST, LOCALIZABLE, COMMENT_BAIT, SAFE (mỗi cái
0 hoặc 1). `total` LUÔN được tính lại từ 6 trường boolean phía server —
không tin vào con số "total" model tự báo cáo, vì LLM occasionally tính
sai tổng đơn giản trong JSON output; validate + tự cộng loại bỏ cả lớp lỗi
đó. Story `safe=0` luôn bị loại dù `total` cao (xem `phase-3-detailed.md`).
"""

import json
import logging
import re
import time

import anthropic

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import claude_compat
import config
from processors.prompt_loader import load_prompt, render
from processors.ai_usage import log_token_usage
from storage.stories import (
    effective_source_score, get_pending, get_story, update_status,
)
from storage.database import get_connection

logger = logging.getLogger(__name__)

_V2_CRITERIA = ("hook", "stakes", "escalation", "twist", "payoff", "emotion", "comment_bait")
_CATEGORIES = {"tra_dua", "gia_dinh", "tinh_cam", "cong_so", "ai_sai", "khac"}
_FORMAT_HINTS = {"conversation", "debate", "narrative"}
_SKELETON_STR_KEYS = ("protagonist", "antagonist", "stakes", "twist",
                      "resolution", "best_line", "verdict")


def _trim_middle(text: str, max_chars: int) -> str:
    """Keep first 2/3 and last 1/3 of the budget, joined by a '[...]' line."""
    if len(text) <= max_chars:
        return text
    head = (max_chars * 2) // 3
    tail = max_chars - head
    return text[:head] + "\n[...]\n" + text[-tail:]


def _validate_v2(result: dict) -> dict:
    """Validate v2 response; recompute quality_score server-side."""
    if not isinstance(result, dict):
        raise ValueError("result must be an object")
    scores = result.get("scores")
    if not isinstance(scores, dict):
        raise ValueError("missing scores")
    clean = {}
    for k in _V2_CRITERIA:
        v = scores.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 10:
            raise ValueError(f"score {k!r} must be an int 1-10, got {v!r}")
        clean[k] = v
    for k in ("safe", "localizable"):
        v = result.get(k)
        if isinstance(v, bool) or v not in (0, 1):
            raise ValueError(f"{k!r} must be 0 or 1, got {v!r}")
    skeleton = result.get("skeleton")
    if not isinstance(skeleton, dict):
        raise ValueError("skeleton must be an object")
    if not isinstance(skeleton.get("beats"), list):
        raise ValueError("skeleton.beats must be a list")
    category = result.get("category")
    if category not in _CATEGORIES:
        category = "khac"
    fmt = result.get("format_hint")
    if fmt not in _FORMAT_HINTS:
        fmt = "narrative"
    parts = result.get("parts")
    if isinstance(parts, bool) or parts not in (1, 2, 3):
        parts = 1
    skel = {k: (skeleton.get(k) if isinstance(skeleton.get(k), str) else "")
            for k in _SKELETON_STR_KEYS}
    skel["beats"] = [str(b) for b in skeleton["beats"]]
    return {
        "scores": clean,
        "safe": result["safe"],
        "localizable": result["localizable"],
        "category": category,
        "format_hint": fmt,
        "parts": parts,
        "skeleton": skel,
        "reason": result.get("reason") if isinstance(result.get("reason"), str) else "",
        "quality_score": round(sum(clean.values()) / 70 * 100),
    }


def _save_v2(story_id: int, result: dict, passes: bool) -> None:
    """Persist status/quality/category and merge metadata.scoring in one transaction."""
    quality = result["quality_score"]
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT metadata FROM stories WHERE id = ?", (story_id,)).fetchone()
        meta = {}
        if row and row["metadata"]:
            try:
                meta = json.loads(row["metadata"]) or {}
            except (json.JSONDecodeError, TypeError):
                meta = {}
        if not isinstance(meta, dict):
            meta = {}
        meta["scoring"] = {
            "version": "v2",
            "scores": result["scores"],
            "format_hint": result["format_hint"],
            "parts": result["parts"],
            "skeleton": result["skeleton"],
            "reason": result["reason"],
        }
        conn.execute(
            "UPDATE stories SET status = ?, quality_score = ?, category = ?, "
            "rubric_score = ?, metadata = ? WHERE id = ?",
            ("pending" if passes else "rejected", quality, result["category"],
             round(quality * 6 / 100), json.dumps(meta, ensure_ascii=False), story_id),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _score_story_v2(story_id: int, story: dict) -> dict | None:
    version = config.DRAMA_SCORER_PROMPT_VERSION
    prompt_template = load_prompt("drama", "scorer", version=version)
    raw = _trim_middle(story["raw_content"] or "", config.DRAMA_SCORER_MAX_CHARS)
    prompt = render(prompt_template, RAW_CONTENT=raw)

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    result = None
    for attempt in range(3):
        try:
            message = client.messages.create(
                model=config.HAIKU_MODEL,
                **claude_compat.request_options(config.HAIKU_MODEL),
                max_tokens=config.DRAMA_SCORER_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
            )
            log_token_usage("drama_scorer", story_id, message)
            response_text = claude_compat.reply_text(message)
            json_match = re.search(r"\{.*\}", response_text, re.DOTALL)
            if not json_match:
                raise json.JSONDecodeError("No JSON object found", response_text, 0)
            result = _validate_v2(json.loads(json_match.group()))
            break
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning("Attempt %d/3: failed to parse v2 score for story %d: %s",
                           attempt + 1, story_id, e)
            continue
        except anthropic.RateLimitError:
            wait = 2 ** (attempt + 1)
            logger.warning("Rate limited scoring story %d, waiting %ds", story_id, wait)
            time.sleep(wait)
            continue
        except anthropic.APIError as e:
            logger.error("API error scoring story %d: %s", story_id, e)
            return None

    if result is None:
        logger.error("Failed to score story %d after 3 attempts", story_id)
        return None

    passes = (result["safe"] == 1 and result["localizable"] == 1
              and result["quality_score"] >= config.DRAMA_QUALITY_MIN)
    _save_v2(story_id, result, passes)
    logger.info("Story %d quality=%d/100 — %s", story_id, result["quality_score"],
                "passes" if passes else "rejected")
    return result


_RUBRIC_KEYS = ("hook_3s", "stakes", "twist", "localizable", "comment_bait", "safe")


def _validate_and_normalize_rubric(result: dict) -> dict:
    """Validate the 6 rubric fields and recompute `total` deterministically.

    Raises:
        ValueError: nếu thiếu field hoặc field không phải 0/1.
    """
    missing = [k for k in _RUBRIC_KEYS if k not in result]
    if missing:
        raise ValueError(f"Missing rubric keys: {missing}")
    for k in _RUBRIC_KEYS:
        if result[k] not in (0, 1):
            raise ValueError(f"Rubric field {k!r} must be 0 or 1, got {result[k]!r}")
    result["total"] = sum(result[k] for k in _RUBRIC_KEYS)
    result.setdefault("reason", "")
    return result


def score_story(story_id: int) -> dict | None:
    """Score one story via Claude Haiku's 6-criteria rubric.

    Updates the story's status: 'rejected' if it fails (safe=0 or total
    below config.DRAMA_SCORE_THRESHOLD), otherwise stays 'pending' — ready
    for the rewriter (Phase 3 EPIC #3.2) — with `rubric_score` recorded.

    Returns the parsed+normalized rubric dict, or None on failure (story
    left untouched so a later run can retry).
    """
    story = get_story(story_id)
    if not story:
        logger.error("Story %d not found", story_id)
        return None

    if config.DRAMA_SCORER_PROMPT_VERSION != "v1":
        return _score_story_v2(story_id, story)
    # v1 rollback path below

    prompt_template = load_prompt("drama", "scorer", version="v1")
    # Truncate like ai_scorer.py/ai_analyzer.py do — keeps token cost bounded
    # for the (rare) unusually long Reddit post.
    prompt = render(prompt_template, RAW_CONTENT=(story["raw_content"] or "")[:4000])

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    result = None

    for attempt in range(3):
        try:
            message = client.messages.create(
                model=config.HAIKU_MODEL,
                **claude_compat.request_options(config.HAIKU_MODEL),
                max_tokens=300,
                messages=[{"role": "user", "content": prompt}],
            )
            log_token_usage("drama_scorer", story_id, message)
            response_text = claude_compat.reply_text(message)
            json_match = re.search(r"\{.*\}", response_text, re.DOTALL)
            if not json_match:
                raise json.JSONDecodeError("No JSON object found", response_text, 0)
            result = _validate_and_normalize_rubric(json.loads(json_match.group()))
            break
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning(
                "Attempt %d/3: failed to parse rubric for story %d: %s",
                attempt + 1, story_id, e,
            )
            continue
        except anthropic.RateLimitError:
            wait = 2 ** (attempt + 1)
            logger.warning("Rate limited scoring story %d, waiting %ds", story_id, wait)
            time.sleep(wait)
            continue
        except anthropic.APIError as e:
            logger.error("API error scoring story %d: %s", story_id, e)
            return None

    if result is None:
        logger.error("Failed to score story %d after 3 attempts", story_id)
        return None

    total = result["total"]
    passes = result["safe"] == 1 and total >= config.DRAMA_SCORE_THRESHOLD
    # Rewriter, bộ đếm kho và xếp hạng đều coi "đã chấm" = có quality_score.
    # Đường rollback v1 vì thế cũng phải ghi cột này (quy đổi thang 6 → 100),
    # nếu không truyện chấm bằng v1 sẽ không bao giờ được viết lại.
    quality = round(total * 100 / 6)
    if passes:
        update_status(story_id, "pending", rubric_score=total, quality_score=quality)
        logger.info("Story %d scored %d/6 — passes, ready for rewrite", story_id, total)
    else:
        update_status(story_id, "rejected", rubric_score=total, quality_score=quality)
        logger.info(
            "Story %d scored %d/6 (safe=%s) — rejected", story_id, total, result["safe"],
        )

    return result


def score_all_pending(limit: int = 20) -> int:
    """Score every pending drama story that hasn't been scored yet.

    Returns the count of stories successfully scored (a story that gets
    scored and then rejected still counts — it was successfully processed).
    """
    if config.DRAMA_SCORER_PROMPT_VERSION != "v1":
        from storage.stories import get_ranked
        pending = get_ranked("pending", "drama")
        pending = [s for s in pending if s.get("quality_score") is None]
        pending.sort(key=lambda s: (s.get("source_score") is None,
                                    -(s.get("source_score") or 0)))
        candidates = pending[:limit]
    else:
        candidates = [
            s for s in get_pending(limit=limit, track="drama")
            if s.get("rubric_score") is None
        ]
    scored = 0
    for story in candidates:
        sscore = effective_source_score(story)
        if (story.get("source") not in config.DRAMA_SCORE_EXEMPT_SOURCES
                and (sscore is None or sscore < config.DRAMA_MIN_SOURCE_SCORE)):
            update_status(story["id"], "parked")
            logger.info("Story %d parked (source_score=%s < %d)", story["id"], sscore,
                        config.DRAMA_MIN_SOURCE_SCORE)
            continue
        if score_story(story["id"]) is not None:
            scored += 1
    logger.info("Scored %d/%d pending drama stories", scored, len(candidates))
    return scored


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    score_all_pending()
