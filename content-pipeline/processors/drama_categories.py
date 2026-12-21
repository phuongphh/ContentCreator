from __future__ import annotations

"""
Drama weekday category plan (part B, behind DRAMA_CATEGORY_PLAN_ENABLED).

Pure helpers: weekday → category schedule (env-overridable), category labels and
hashtags, scorer style hint, and story selection by category. No network, no model.
"""

import json
import logging
from datetime import date, datetime

import config_drama

logger = logging.getLogger(__name__)

_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_LABELS = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật")

CATEGORY_LABELS = {
    "tinh_cam": "tình cảm",
    "gia_dinh": "gia đình",
    "tra_dua": "trả đũa",
    "cong_so": "công sở",
    "ai_sai": "ai sai",
    "khac": "khác",
}
CATEGORY_HASHTAGS = {
    "tinh_cam": "#ChuyenTinhCam",
    "gia_dinh": "#ChuyenGiaDinh",
    "tra_dua": "#TraDua",
    "cong_so": "#ChuyenCongSo",
    "ai_sai": "#AiSai",
}
_STYLES = ("narrative", "conversation", "debate")


def enabled() -> bool:
    return bool(config_drama.DRAMA_CATEGORY_PLAN_ENABLED)


def _parse_schedule(raw: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for part in (raw or "").split(","):
        day, _, cat = part.partition("=")
        day, cat = day.strip().lower()[:3], cat.strip().lower()
        if day in _DAY_KEYS and cat:
            out[_DAY_KEYS.index(day)] = cat
    return out


def category_schedule() -> dict[int, str]:
    """weekday (0=Mon) → category. Env values override the default per weekday."""
    schedule = _parse_schedule(config_drama.DRAMA_CATEGORY_WEEKLY_DEFAULT)
    schedule.update(_parse_schedule(config_drama.DRAMA_CATEGORY_WEEKLY))
    return schedule


def category_for_date(day: date | datetime) -> str:
    return category_schedule().get(day.weekday(), "khac")


def scheduled_categories() -> list[str]:
    """Distinct categories in the weekly plan, in weekday order."""
    seen: list[str] = []
    for wd in sorted(category_schedule()):
        cat = category_schedule()[wd]
        if cat not in seen:
            seen.append(cat)
    return seen


def category_label(cat: str | None) -> str:
    return CATEGORY_LABELS.get(cat or "khac", cat or "khác")


def day_label(day: date | datetime) -> str:
    return f"{_DAY_LABELS[day.weekday()]} {day.strftime('%d/%m/%Y')}"


def story_category(story: dict) -> str:
    return (story.get("category") or "khac").strip().lower() or "khac"


def category_hashtag(cat: str | None) -> str:
    return CATEGORY_HASHTAGS.get((cat or "khac").strip().lower(), "")


def style_hint(story: dict) -> str:
    """Scorer's suggested narrative style; narrative when missing/invalid."""
    meta = story.get("metadata")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (ValueError, TypeError):
            meta = None
    scoring = meta.get("scoring") if isinstance(meta, dict) else None
    hint = scoring.get("format_hint") if isinstance(scoring, dict) else None
    return hint if hint in _STYLES else "narrative"


def pick_for_category(ranked: list[dict], cat: str) -> dict | None:
    """First (highest ranked) story of `cat` from a score-ranked list."""
    return next((s for s in ranked if story_category(s) == cat), None)


def stock_by_category(approved: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for story in approved:
        cat = story_category(story)
        counts[cat] = counts.get(cat, 0) + 1
    return counts
