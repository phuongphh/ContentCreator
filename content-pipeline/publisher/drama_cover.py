from __future__ import annotations

"""
Drama Shorts covers (owner-approved, flag DRAMA_COVER_ENABLED, default OFF).

Cover state is kept SEPARATELY from publish state, keyed by the original YouTube
video id, in a small JSON file. The post scheduler calls three hooks:

  mark_eligible()  when a drama video is queued while the flag is on
                   (videos queued before the flag was on never qualify -> no backfill)
  on_published()   when that video's upload succeeded (starts the 24h window)
  tick()           every scheduler tick: videos.list processingStatus, and only
                   after "succeeded" thumbnails.set — once, never blocking others

Nothing here can undo or repeat a publish: every hook swallows its own errors.
Flag OFF -> every hook returns immediately (no state, no render, no YouTube call,
no Telegram).
"""

import logging
import os
import json
import subprocess
import threading
from datetime import datetime, timedelta

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
import config_drama
from runtime_mode import data_path, state_path

logger = logging.getLogger(__name__)

DRAMA_CHANNEL = "drama_youtube"
WINDOW = timedelta(hours=24)       # hard window from successful publish
RECENT_COVERS = 10                 # backgrounds of the last N covers are avoided
MAX_ATTEMPTS = 5                   # retryable errors (network/quota/unrelated 403)
VERIFY_URL = "https://youtube.com/verify"

STATE_FILE = state_path(
    "drama_covers.json",
    os.path.join(os.path.dirname(__file__), "..", "storage", "drama_covers.json"))
COVER_DIR = data_path(
    "covers", os.path.join(os.path.dirname(__file__), "..", "video", "assets", "covers"))


_STATE_LOCK = threading.RLock()


# Beats that say most about the story, in the order they are searched.
_COVER_BEATS = ("opening", "turn", "escalation")


def _background_queries(video: dict) -> list[str]:
    """Pexels searches for one cover, best first.

    The story's short English scene phrases come first: `thumbnail_prompt` is a
    long, often Vietnamese, image description that a stock search matches badly.
    The channel's generic mood is last, so an empty search still finds a photo.
    """
    data: dict = {}
    try:
        if video.get("story_id"):
            from storage.stories import get_story
            raw = (get_story(video["story_id"]) or {}).get("rewritten_content")
            raw = json.loads(raw) if isinstance(raw, str) else raw
            data = raw if isinstance(raw, dict) else {}
    except Exception as e:  # noqa: BLE001
        logger.warning("Story lookup for cover failed (non-fatal): %s", e)
    from processors.drama_bg_queries import extract_bg_queries
    phrases = extract_bg_queries(data)
    queries = []
    for beat in _COVER_BEATS:
        value = phrases.get(beat)
        queries.append(value[0] if isinstance(value, list) else value)
    queries.append(str(data.get("thumbnail_prompt") or "").strip()[:80])
    queries.append(config.DRAMA_PHOTO_GENERIC_QUERY)
    return list(dict.fromkeys(q for q in queries if q))


def enabled() -> bool:
    return bool(config_drama.DRAMA_COVER_ENABLED)


# --------------------------------------------------------------------------- state

def _empty_state() -> dict:
    return {"videos": {}, "eligible": {}, "alerts": {},
            "recent_backgrounds": [], "story_backgrounds": {}}


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            base = _empty_state()
            base.update(data)
            return base
    except (OSError, ValueError):
        pass
    return _empty_state()


def save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(STATE_FILE)), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


# --------------------------------------------------------------------------- hooks

def mark_eligible(video: dict, channel_key: str) -> bool:
    """Called when a video is queued. Only NEW drama YouTube videos qualify."""
    if not enabled() or channel_key != DRAMA_CHANNEL:
        return False
    try:
        if (video.get("track") or "drama") != "drama":
            return False
        with _STATE_LOCK:
            state = load_state()
            state["eligible"][str(video["id"])] = True
            save_state(state)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Cover eligibility mark failed (non-fatal): %s", e)
        return False


def on_published(video_id: int, channel_key: str, youtube_video_id: str | None,
                 now: datetime | None = None) -> bool:
    """Start tracking the cover of an eligible, just-published video."""
    if not enabled() or channel_key != DRAMA_CHANNEL or not youtube_video_id:
        return False
    try:
        now = now or datetime.now()
        from storage.database import get_video
        video = get_video(video_id) or {"id": video_id}
        with _STATE_LOCK:
            state = load_state()
            if not state["eligible"].get(str(video_id)):
                return False  # queued before the flag was on -> never backfilled
            if youtube_video_id in state["videos"]:
                return False
            state["videos"][youtube_video_id] = {
                "video_id": video["id"], "channel_key": channel_key,
                "story_id": video.get("story_id"), "status": "pending",
                "published_at": now.isoformat(timespec="seconds"),
                "attempts": 0, "last_error": None, "cover_path": None,
            }
            save_state(state)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Cover enrolment failed (non-fatal): %s", e)
        return False


# ------------------------------------------------------------------ background pick

def search_stills(query: str) -> list[dict]:
    """Pexels photo candidates (existing integration)."""
    from video import pexels_downloader as pex
    if not config.PEXELS_API_KEY:
        return []
    return pex._search_photos(query, per_page=15, orientation="portrait")


def download_still(url: str, out_path: str) -> bool:
    from video import pexels_downloader as pex
    return pex._download_file(url, out_path)


def extract_frame(video_path: str, out_path: str) -> bool:
    """One frame from the video itself (ffmpeg), the no-Pexels fallback."""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        r = subprocess.run(
            ["ffmpeg", "-y", "-ss", "2", "-i", video_path, "-frames:v", "1",
             "-q:v", "2", out_path],
            capture_output=True, timeout=60)
        return r.returncode == 0 and os.path.exists(out_path)
    except Exception as e:  # noqa: BLE001
        logger.warning("Frame extraction failed: %s", e)
        return False


def _first_downloaded(candidates: list, bg_dir: str) -> tuple[str | None, str | None]:
    """(key, path) of the first candidate that is on disk or downloads."""
    for key, url in candidates:
        path = os.path.join(bg_dir, key.replace(":", "_") + ".jpg")
        if os.path.exists(path) or download_still(url, path):
            return key, path
    return None, None


def _pick_background(state: dict, video: dict, story_key: str | None) -> str | None:
    """Background image path: shared per story, else Pexels still, else video frame."""
    shared = state["story_backgrounds"].get(story_key) if story_key else None
    if shared and os.path.exists(shared.get("path", "")):
        return shared["path"]  # continuity overrides the recent-cover preference

    bg_dir = os.path.join(COVER_DIR, "backgrounds")
    os.makedirs(bg_dir, exist_ok=True)
    recent = state["recent_backgrounds"][-RECENT_COVERS:]
    chosen_key, chosen_path = None, None
    try:
        used_before = []
        for query in _background_queries(video):
            fresh = []
            for photo in search_stills(query) or []:
                src = photo.get("src") or {}
                url = src.get("large2x") or src.get("large") or src.get("original")
                if photo.get("id") is not None and url:
                    key = f"pexels:{photo['id']}"
                    (used_before if key in recent else fresh).append((key, url))
            chosen_key, chosen_path = _first_downloaded(fresh, bg_dir)
            if chosen_path:
                break
        else:
            chosen_key, chosen_path = _first_downloaded(used_before, bg_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("Pexels cover search failed: %s", e)

    if not chosen_path:
        vpath = video.get("video_path")
        path = os.path.join(bg_dir, f"frame_{video['id']}.jpg")
        if extract_frame(vpath or "", path):
            chosen_key, chosen_path = f"frame:{video['id']}", path
    if not chosen_path:
        return None

    state["recent_backgrounds"] = ([k for k in recent if k != chosen_key] + [chosen_key])[-RECENT_COVERS:]
    if story_key:
        state["story_backgrounds"][story_key] = {"key": chosen_key, "path": chosen_path}
    return chosen_path


def _render_for(state: dict, entry: dict, video: dict) -> str | None:
    from video.cover_renderer import render_cover
    story_key = str(video["story_id"]) if video.get("story_id") else None
    bg = _pick_background(state, video, story_key)
    if not bg:
        return None
    title = (video.get("youtube_title") or video.get("tiktok_caption") or "").replace("#Shorts", "").strip()
    out = os.path.join(COVER_DIR, f"cover_{entry['video_id']}.jpg")
    render_cover(bg, title, out)
    return out


# --------------------------------------------------------------------------- tick

def _default_service(channel_key: str):
    from publisher.youtube_uploader import _get_authenticated_service, resolve_token_file
    return _get_authenticated_service(resolve_token_file(channel_key))


def _alert_denied(state: dict, channel_key: str, message: str) -> None:
    alerts = state["alerts"].setdefault(channel_key, {})
    if alerts.get("denied_alerted"):
        return
    try:
        from channels import get_channel
        name = get_channel(channel_key)["name"]
    except Exception:  # noqa: BLE001
        name = channel_key
    text = (f"⚠️ Kênh {name} không được phép đặt cover tuỳ chỉnh cho video.\n"
            f"YouTube trả về: {message}\n"
            f"Xác minh tài khoản: {VERIFY_URL}")
    try:
        from notifier.telegram_bot import send_alert
        if send_alert(text) is not False:
            alerts["denied_alerted"] = True
    except Exception as e:  # noqa: BLE001
        logger.warning("Cover permission alert failed (non-fatal): %s", e)


def tick(now: datetime | None = None, service_factory=None, get_video=None) -> dict:
    """Process pending covers. Never raises; one video's failure never blocks others."""
    summary = {"sent": 0, "pending": 0, "denied": 0, "failed": 0, "expired": 0}
    if not enabled():
        return summary
    try:
        state = load_state()
    except Exception as e:  # noqa: BLE001
        logger.warning("Cover state unreadable: %s", e)
        return summary
    if not any(e.get("status") == "pending" for e in state["videos"].values()):
        return summary

    from publisher import youtube_uploader as yu
    if get_video is None:
        from storage.database import get_video
    service_factory = service_factory or _default_service
    now = now or datetime.now()
    services: dict = {}

    for yt_id, entry in list(state["videos"].items()):
        if entry.get("status") != "pending":
            continue
        try:
            published = datetime.fromisoformat(entry["published_at"])
            if now - published > WINDOW:
                entry["status"] = "expired"
                summary["expired"] += 1
                continue
            ch = entry["channel_key"]
            if ch not in services:
                services[ch] = service_factory(ch)
            service = services[ch]
            if not service:
                summary["pending"] += 1
                continue
            if yu.get_processing_status(service, yt_id) != "succeeded":
                summary["pending"] += 1
                continue

            video = get_video(entry["video_id"]) or {}
            if not entry.get("cover_path") or not os.path.exists(entry["cover_path"]):
                video.setdefault("id", entry["video_id"])
                entry["cover_path"] = _render_for(state, entry, video)
            if not entry["cover_path"]:
                entry["attempts"] += 1
                entry["last_error"] = "cover render failed"
                if entry["attempts"] >= MAX_ATTEMPTS:
                    entry["status"] = "failed"
                    summary["failed"] += 1
                else:
                    summary["pending"] += 1
                continue

            entry["attempts"] += 1
            try:
                yu.set_cover(service, yt_id, entry["cover_path"])
            except Exception as e:  # noqa: BLE001
                info = yu.parse_http_error(e)
                if yu.is_thumbnail_permission_denied(e):
                    entry["status"] = "denied"
                    entry["last_error"] = info["message"]
                    summary["denied"] += 1
                    _alert_denied(state, ch, info["message"])
                elif info["status"] == 400 or entry["attempts"] >= MAX_ATTEMPTS:
                    entry["status"] = "failed"  # bad image / retries exhausted
                    entry["last_error"] = f"{info['status']} {info['reason']}"
                    summary["failed"] += 1
                else:
                    entry["last_error"] = f"{type(e).__name__} {info['status']} {info['reason']}"
                    summary["pending"] += 1
                continue
            entry["status"] = "succeeded"
            entry["last_error"] = None
            state["alerts"].setdefault(ch, {})["denied_alerted"] = False
            summary["sent"] += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("Cover tick error for %s (non-fatal): %s", yt_id, type(e).__name__)
            summary["pending"] += 1
    try:
        with _STATE_LOCK:
            # Merge into a fresh read so eligibility/enrolment saved by other
            # hooks while this tick was running is not lost.
            fresh = load_state()
            fresh["videos"].update(state["videos"])
            for key in ("alerts", "recent_backgrounds", "story_backgrounds"):
                fresh[key] = state[key]
            save_state(fresh)
    except Exception as e:  # noqa: BLE001
        logger.warning("Cover state save failed: %s", e)
    return summary
