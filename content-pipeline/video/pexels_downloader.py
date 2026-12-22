from __future__ import annotations

"""
Pexels Video Downloader — Tự động tải background video miễn phí từ Pexels.

Pexels API miễn phí, chỉ cần API key (đăng ký tại pexels.com/api).

Features:
- Tìm background phù hợp theo keywords của bài viết
- Cache local với tên semantic (tránh tải lại)
- Fallback: article keywords → generic tech queries → cached files → default path
"""

import hashlib
import json
import logging
import os
import random
import re
import subprocess
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
import config_drama
from runtime_mode import data_path

logger = logging.getLogger(__name__)

PEXELS_API_BASE = "https://api.pexels.com"

# NotoSans variable font for Vietnamese subtitle rendering (Google Fonts)
# NotoSans-Bold.ttf was replaced by a variable font in the google/fonts repo
_NOTO_FONT_URL = (
    "https://raw.githubusercontent.com/google/fonts/main/ofl/notosans/NotoSans%5Bwdth%2Cwght%5D.ttf"
)
_FONT_PATH = os.path.join(os.path.dirname(__file__), "assets", "fonts", "NotoSans-Bold.ttf")

# Search queries cho background video phù hợp với kênh AI/tech
SEARCH_QUERIES = [
    "abstract technology",
    "futuristic particles",
    "digital network",
    "blue gradient motion",
    "minimal abstract loop",
]

CACHE_DIR = data_path("cache/backgrounds", os.path.join(os.path.dirname(__file__), "assets", "backgrounds", "cache"))
# Still-photo cache (drama scene fallback — see get_photos). Separate from the
# video cache so orientation-suffix scans over *.mp4 never see photo files.
PHOTO_CACHE_DIR = data_path("cache/photos", os.path.join(os.path.dirname(__file__), "assets", "backgrounds", "photo_cache"))

# Tracks the last FATAL Pexels API error so callers stop retrying:
#   "auth"    — HTTP 401/403: key rejected for real
#   "blocked" — HTTP 403 with a Cloudflare "error code: 10xx" body (issue #97):
#               the key is FINE, the request itself is WAF-blocked (e.g. bad
#               User-Agent or flagged IP) — retrying other queries is pointless.
# Reset to None on success / non-fatal errors.
_last_pexels_error: str | None = None
_FATAL_PEXELS_ERRORS = ("auth", "blocked")

# Cloudflare rejects clients it dislikes (urllib's default "Python-urllib/3.x"
# User-Agent, flagged IPs) with 403 + either a plain-text body "error code:
# 1010" (issue #97) or a full HTML block page carrying
# `<span class="cf-error-code">1010</span>` — match both.
# Same detection as video/asset_key_health.py — keep the two in sync.
_CF_BLOCK_RE = re.compile(
    rb"error code:?\s*(10\d\d)|cf-error-code[^>]*>\s*(10\d\d)",
    re.IGNORECASE,
)


def _cloudflare_block_code(err: HTTPError) -> str | None:
    """Cloudflare block code ("1010"…) from the error body; None if not a WAF block."""
    try:
        # Cloudflare's HTML block pages are long — read deep enough to see the code.
        body = err.read(4096)
    except Exception:
        return None
    m = _CF_BLOCK_RE.search(body or b"")
    if not m:
        return None
    return next(g for g in m.groups() if g).decode()


def get_video_duration(video_path: str) -> float:
    """Return the duration of a video file in seconds using ffprobe.

    Returns 0.0 if ffprobe is unavailable or the file cannot be probed.
    """
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "quiet",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video_path,
            ],
            capture_output=True, text=True, timeout=10,
        )
        return float(result.stdout.strip())
    except Exception:
        return 0.0


def _choose_variety(ranked: list[str], avoid: set[str], top_k: int) -> str:
    """Pick from the *top_k* best-ranked clips, avoiding recently-used ones (pure).

    Keeps the duration-match guarantee (only ever picks among the closest-fit
    clips) while rotating across them so same-length videos don't all reuse the
    single closest clip. Falls back to the full top_k slice when every candidate
    in it was used recently. top_k=1 reproduces the old deterministic pick.
    """
    k = max(1, min(top_k, len(ranked)))
    top = ranked[:k]
    preferred = [p for p in top if os.path.basename(p) not in avoid]
    return random.choice(preferred or top)


def _select_best_background(paths: list[str], audio_duration: float,
                            avoid: set[str] | None = None,
                            top_k: int = 1) -> str:
    """Select a background video whose duration best matches the audio.

    Strategy:
    - Prefer the video whose duration is closest to *audio_duration* to
      minimise looping (for shorter videos) or wasted footage (for longer ones).
    - When audio_duration is unknown (≤ 0) fall back to random selection.
    - With *top_k* > 1, choose randomly among the top_k closest clips while
      avoiding the *avoid* set (recently-used basenames) — this adds variety
      without straying from a good duration fit. The default (top_k=1, no avoid)
      preserves the legacy deterministic closest-fit pick.

    Args:
        paths: Non-empty list of candidate video file paths.
        audio_duration: Target duration in seconds (0 means unknown).
        avoid: Basenames to skip when an equally-good alternative exists.
        top_k: How many of the closest clips to randomise among.

    Returns:
        The chosen video path.
    """
    avoid = avoid or set()

    if len(paths) == 1:
        logger.info("Background selected (only candidate): %s",
                    os.path.basename(paths[0]))
        return paths[0]

    if audio_duration <= 0:
        pool = [p for p in paths if os.path.basename(p) not in avoid] or paths
        chosen = random.choice(pool)
        logger.info("Background selected (random, %d candidates): %s",
                    len(paths), os.path.basename(chosen))
        return chosen

    scored: list[tuple[float, str]] = []
    for path in paths:
        dur = get_video_duration(path)
        if dur <= 0:
            continue  # ffprobe unavailable or corrupt file — skip
        diff = abs(dur - audio_duration)
        scored.append((diff, path))
        logger.debug("Candidate %s: duration=%.1fs, diff=%.1fs",
                     os.path.basename(path), dur, diff)

    if not scored:
        chosen = random.choice(paths)
        logger.info("Background selected (no probeable durations, random): %s",
                    os.path.basename(chosen))
        return chosen

    scored.sort(key=lambda x: x[0])
    ranked = [p for _diff, p in scored]
    chosen = _choose_variety(ranked, avoid, top_k)
    logger.info(
        "Background selected (duration-match, audio=%.1fs, top_k=%d): %s",
        audio_duration, max(1, min(top_k, len(ranked))), os.path.basename(chosen),
    )
    return chosen


def _recent_file() -> str:
    """Path of the small JSON log of recently-used background basenames."""
    return os.path.join(CACHE_DIR, ".recent_backgrounds.json")


def _load_recent() -> list[str]:
    """Load the recently-used background basenames (newest last); [] on error."""
    try:
        with open(_recent_file(), encoding="utf-8") as f:
            data = json.load(f)
        return [str(x) for x in data] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _record_used(path: str | None, window: int) -> None:
    """Append *path*'s basename to the recent-use log, capped at *window*.

    Best-effort: a failure to persist history must never break composition.
    """
    if not path:
        return
    name = os.path.basename(path)
    recent = [n for n in _load_recent() if n != name]
    recent.append(name)
    recent = recent[-max(1, window):]
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(_recent_file(), "w", encoding="utf-8") as f:
            json.dump(recent, f)
    except OSError as e:
        logger.debug("Could not persist background history: %s", e)


def _select_with_variety(paths: list[str], audio_duration: float) -> str | None:
    """Duration-match selection with cross-video anti-repeat (production path).

    Wraps _select_best_background with the recent-use history + config knobs so
    callers get rotation across runs. Returns None only for an empty pool.
    """
    if not paths:
        return None
    chosen = _select_best_background(paths, audio_duration,
                                     avoid=set(_load_recent()),
                                     top_k=config.BG_VARIETY_TOPK)
    _record_used(chosen, config.BG_RECENT_WINDOW)
    return chosen


def _ensure_keyword_clips(keyword_queries: list[str], orientation: str) -> None:
    """Download up to BG_KEYWORD_DOWNLOADS clips for uncached article keywords.

    Channel-owner report (07/2026): every AI video reused the same handful of
    generic backgrounds. Root cause: the cache-first pass below returns as soon
    as ANY query has a cached clip — and the generic SEARCH_QUERIES get cached
    on day one, so article-specific keyword clips were NEVER downloaded again
    and the pool froze. This pass grows the pool with on-topic clips (bounded
    per video; Pexels free tier is ~200 req/hour so 2 searches are trivial).
    Best-effort: any failure just leaves the pool as-is.
    """
    budget = config.BG_KEYWORD_DOWNLOADS
    if budget <= 0 or not config.PEXELS_API_KEY:
        return
    for query in keyword_queries:
        if budget <= 0:
            return
        if os.path.exists(_cached_path(query, orientation)):
            continue
        path = _search_and_download(query, orientation)
        if _last_pexels_error in _FATAL_PEXELS_ERRORS:
            logger.error("Pexels rejected our requests (%s) — skipping keyword downloads",
                         _last_pexels_error)
            return
        budget -= 1  # one search consumed whether or not a clip matched


def get_background(keywords: list[str] | None = None,
                   orientation: str = "landscape",
                   audio_duration: float = 0.0) -> str | None:
    """Find or download a background video matching article keywords.

    Selection strategy:
    0. Download up to BG_KEYWORD_DOWNLOADS fresh clips for THIS article's
       keywords when they aren't cached yet (keeps the pool growing and
       on-topic — see _ensure_keyword_clips).
    1. Prefer clips cached for the article's own keywords (content match);
       otherwise the whole cached pool. Pick the one whose duration is
       closest to *audio_duration* with the anti-repeat variety window.
    2. If no cache → download from Pexels using keywords, then generic queries
    3. Fall back to any cached file with matching orientation (duration-matched)
    4. Fall back to default background path from config

    Args:
        keywords: Article-derived search terms (e.g. ["ChatGPT", "AI productivity"]).
        orientation: "landscape" (16:9) or "portrait" (9:16).
        audio_duration: TTS audio length in seconds used to pick the best-fit
            background (minimises looping). Pass 0 to skip duration matching.

    Returns:
        Path to a video file, or None if nothing available.
    """
    os.makedirs(CACHE_DIR, exist_ok=True)

    keyword_queries = [q for q in (keywords or []) if q and q.strip()]
    queries = keyword_queries + SEARCH_QUERIES

    # Pass 0: make sure this article's own keyword clips exist in the cache.
    _ensure_keyword_clips(keyword_queries, orientation)

    # Pass 1: collect cached backgrounds — article-keyword clips separately, so
    # a content-matched clip always beats a generic one when both exist.
    keyword_cached: list[str] = []
    for query in keyword_queries:
        cached = _cached_path(query, orientation)
        if os.path.exists(cached) and cached not in keyword_cached:
            keyword_cached.append(cached)
    if keyword_cached:
        return _select_with_variety(keyword_cached, audio_duration)

    cached_paths: list[str] = []
    for query in queries:
        cached = _cached_path(query, orientation)
        if os.path.exists(cached) and cached not in cached_paths:
            cached_paths.append(cached)

    if cached_paths:
        return _select_with_variety(cached_paths, audio_duration)

    # Pass 2: nothing cached — try downloading for each query until one succeeds.
    if config.PEXELS_API_KEY:
        for query in queries:
            path = _search_and_download(query, orientation)
            if path is None and _last_pexels_error in _FATAL_PEXELS_ERRORS:
                logger.error("Pexels rejected our requests (%s) — skipping remaining queries",
                             _last_pexels_error)
                break
            if path:
                return path
    else:
        logger.warning("PEXELS_API_KEY not configured — will use cached backgrounds only")

    # Pass 3: fall back to any cached file matching orientation (duration-matched)
    fallback = _any_cached(orientation, audio_duration)
    if fallback:
        logger.info("Falling back to cached background: %s", fallback)
        return fallback

    # Pass 4: default path from config
    default = config.BG_VIDEO_PORTRAIT if orientation == "portrait" else config.BG_VIDEO_LANDSCAPE
    if os.path.exists(default):
        logger.info("Falling back to default background: %s", default)
        return default

    logger.warning("No background video available for orientation=%s", orientation)
    return None


def get_backgrounds(keywords: list[str] | None = None,
                    orientation: str = "landscape",
                    audio_duration: float = 0.0,
                    count: int = 1) -> list[str]:
    """Return up to *count* distinct background clips (multi-clip mode, P1).

    Reuses the cache + download + fallback logic of get_background. For count<=1
    this is equivalent to a single-element get_background result.

    Returns a (possibly empty) list of distinct file paths.
    """
    if count <= 1:
        single = get_background(keywords, orientation, audio_duration)
        return [single] if single else []

    os.makedirs(CACHE_DIR, exist_ok=True)
    keyword_queries = [q for q in (keywords or []) if q and q.strip()]
    queries = keyword_queries + SEARCH_QUERIES
    collected: list[str] = []

    # Pass 0: grow the pool with this article's own keyword clips (bounded) —
    # keyword queries come first in `queries`, so freshly-downloaded on-topic
    # clips are also the first ones collected below.
    _ensure_keyword_clips(keyword_queries, orientation)

    # Pass 1: cached clips for this orientation.
    for query in queries:
        cached = _cached_path(query, orientation)
        if os.path.exists(cached) and cached not in collected:
            collected.append(cached)
        if len(collected) >= count:
            return collected[:count]

    # Pass 2: download more until we reach count.
    if config.PEXELS_API_KEY:
        for query in queries:
            if len(collected) >= count:
                break
            path = _search_and_download(query, orientation)
            if path is None and _last_pexels_error in _FATAL_PEXELS_ERRORS:
                logger.error("Pexels rejected our requests (%s) — stopping multi-bg download",
                             _last_pexels_error)
                break
            if path and path not in collected:
                collected.append(path)

    # Pass 3: fall back to any single cached clip so we never return empty
    # when something usable exists.
    if not collected:
        fallback = _any_cached(orientation, audio_duration)
        if fallback:
            collected.append(fallback)

    return collected[:count]


def get_photos(query: str, count: int = 3,
               orientation: str = "portrait") -> list[str]:
    """Return up to *count* cached-or-downloaded Pexels PHOTOS for *query*.

    Drama scene fallback (channel-owner request 07/2026): khi Replicate không
    sinh được ảnh AI và story chưa có ảnh cache, scene từng rơi về màu đơn
    sắc — chủ kênh muốn MỌI scene đều là ảnh. Ảnh stock Pexels (cùng API key
    đang dùng cho video nền) là tầng ảnh dự phòng không phụ thuộc Replicate.

    Cache-first theo (query, orientation, index) — một story chỉ tốn đúng 1
    search + tối đa *count* download một lần duy nhất; chạy lại là cache hit.
    Trả về list có thể rỗng (không có key / không có kết quả / bị chặn) —
    caller tự lo fallback tiếp theo.
    """
    if not query or not query.strip():
        return []
    count = max(1, count)
    os.makedirs(PHOTO_CACHE_DIR, exist_ok=True)
    key = _cache_key(query, orientation)

    cached = sorted(
        os.path.join(PHOTO_CACHE_DIR, f)
        for f in os.listdir(PHOTO_CACHE_DIR)
        if f.startswith(f"{key}_") and f.endswith(".jpg")
    )
    if cached:
        return cached[:count]

    if not config.PEXELS_API_KEY:
        logger.info("PEXELS_API_KEY not configured — no photo fallback available")
        return []

    photos = _search_photos(query, per_page=count * 2, orientation=orientation)
    results: list[str] = []
    for photo in photos:
        if len(results) >= count:
            break
        src = photo.get("src") or {}
        # large2x (~1880px wide) upscales cleanly to 1080x1920 after crop-fill;
        # "original" can be tens of MB — wasteful for a background.
        url = src.get("large2x") or src.get("large") or src.get("original")
        if not url:
            continue
        out = os.path.join(PHOTO_CACHE_DIR, f"{key}_{len(results)}.jpg")
        if _download_file(url, out):
            results.append(out)
    return results


def _search_photos(query: str, per_page: int = 6,
                   orientation: str = "portrait") -> list[dict]:
    """Search Pexels photo API. Same auth/UA/error handling as _search_videos."""
    global _last_pexels_error
    pexels_orient = "portrait" if orientation == "portrait" else "landscape"
    url = (f"{PEXELS_API_BASE}/v1/search"
           f"?query={quote(query)}&per_page={per_page}&orientation={pexels_orient}")
    try:
        req = Request(url, headers={
            "Authorization": config.PEXELS_API_KEY,
            "User-Agent": config.HTTP_USER_AGENT,
        })
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
        _last_pexels_error = None
        return data.get("photos", [])
    except HTTPError as e:
        if e.code in (401, 403):
            cf = _cloudflare_block_code(e)
            if cf:
                _last_pexels_error = "blocked"
                logger.error(
                    "Pexels photo request blocked by Cloudflare (HTTP %d, error code %s) — "
                    "NOT an API key problem; check HTTP_USER_AGENT in .env or a flagged IP",
                    e.code, cf)
            else:
                _last_pexels_error = "auth"
                logger.error("Pexels API key invalid or expired (HTTP %d) — check PEXELS_API_KEY in .env", e.code)
        else:
            _last_pexels_error = None
            logger.error("Pexels photo search failed for '%s': %s", query, e)
        return []
    except Exception as e:
        _last_pexels_error = None
        logger.error("Pexels photo search failed for '%s': %s", query, e)
        return []


def download_font(force: bool = False) -> bool:
    """Download NotoSans-Bold.ttf from Google Fonts if not already present.

    Returns True if the font is ready (already exists or downloaded successfully).
    """
    if os.path.exists(_FONT_PATH) and not force:
        logger.debug("Font already exists: %s", _FONT_PATH)
        return True

    os.makedirs(os.path.dirname(_FONT_PATH), exist_ok=True)
    logger.info("Downloading NotoSans-Bold.ttf for Vietnamese subtitle rendering...")

    try:
        req = Request(_NOTO_FONT_URL, headers={"User-Agent": config.HTTP_USER_AGENT})
        with urlopen(req, timeout=30) as resp:
            with open(_FONT_PATH, "wb") as f:
                f.write(resp.read())
        size_kb = os.path.getsize(_FONT_PATH) / 1024
        logger.info("Font downloaded: %.1f KB → %s", size_kb, _FONT_PATH)
        return True
    except Exception as e:
        logger.error("Font download failed: %s", e)
        if os.path.exists(_FONT_PATH):
            os.remove(_FONT_PATH)
        return False


def download_backgrounds(force: bool = False) -> bool:
    """Download generic background videos if not already cached.

    With force=True, re-downloads ALL generic SEARCH_QUERIES for both
    orientations, refreshing the cache pool and ensuring maximum variety
    for future background selection.

    Returns True if at least one background is ready per orientation.
    """
    if force and config.PEXELS_API_KEY:
        logger.info("Force-refreshing background cache for all %d generic queries...",
                    len(SEARCH_QUERIES))
        for query in SEARCH_QUERIES:
            for orient in ("landscape", "portrait"):
                result = _search_and_download(query, orient)
                if _last_pexels_error in _FATAL_PEXELS_ERRORS:
                    logger.error("Pexels rejected our requests (%s) — aborting force refresh",
                                 _last_pexels_error)
                    break
                if not result:
                    logger.warning("Could not download '%s' %s background", query, orient)
            if _last_pexels_error in _FATAL_PEXELS_ERRORS:
                break

    landscape = get_background(orientation="landscape")
    portrait = get_background(orientation="portrait")

    ok = True
    if not landscape:
        logger.warning("Could not find landscape background video")
        ok = False
    if not portrait:
        logger.warning("Could not find portrait background video")
        ok = False
    return ok


def refresh_backgrounds() -> bool:
    """Force re-download fresh background videos."""
    return download_backgrounds(force=True)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _cache_key(query: str, orientation: str) -> str:
    """Create a filesystem-safe cache key from query + orientation.

    Format: {sanitized_query}_{orientation}_{hash8}
    """
    sanitized = query.lower().strip().replace(" ", "_")
    # Keep only safe chars
    sanitized = "".join(c for c in sanitized if c.isalnum() or c == "_")
    # Add short hash to avoid collisions from sanitization
    h = hashlib.md5(f"{query}|{orientation}".encode()).hexdigest()[:8]
    return f"{sanitized}_{orientation}_{h}"


def _cached_path(query: str, orientation: str) -> str:
    """Return the expected cache file path for a query + orientation."""
    return os.path.join(CACHE_DIR, f"{_cache_key(query, orientation)}.mp4")


def _any_cached(orientation: str, audio_duration: float = 0.0) -> str | None:
    """Return the best-fit cached video matching orientation, or None.

    Uses duration-matching when audio_duration is known, otherwise random.
    """
    if not os.path.isdir(CACHE_DIR):
        return None
    suffix = f"_{orientation}_"
    matches = [
        os.path.join(CACHE_DIR, fname)
        for fname in os.listdir(CACHE_DIR)
        if fname.endswith(".mp4") and suffix in fname
    ]
    return _select_with_variety(matches, audio_duration) if matches else None


def _search_and_download(query: str, orientation: str) -> str | None:
    """Search Pexels for a video matching query and download to cache."""
    output_path = _cached_path(query, orientation)

    videos = _search_videos(query, per_page=5, orientation=orientation)
    if not videos:
        return None

    for video in videos:
        files = video.get("video_files", [])
        best = _find_best_file(files, orientation=orientation)
        if best:
            if _download_file(best["link"], output_path):
                logger.info("Downloaded Pexels background: '%s' → %s", query, output_path)
                return output_path

    return None


def _search_videos(query: str, per_page: int = 5,
                   orientation: str = "landscape", timeout: float = 15) -> list[dict]:
    """Search Pexels for videos."""
    global _last_pexels_error
    pexels_orient = "portrait" if orientation == "portrait" else "landscape"
    encoded_query = quote(query)
    url = (f"{PEXELS_API_BASE}/videos/search"
           f"?query={encoded_query}&per_page={per_page}&orientation={pexels_orient}")

    try:
        # User-Agent is mandatory: urllib's default "Python-urllib/3.x" gets a
        # Cloudflare 403 (error code 1010) that looks like a bad key (issue #97).
        req = Request(url, headers={
            "Authorization": config.PEXELS_API_KEY,
            "User-Agent": config.HTTP_USER_AGENT,
        })
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
        _last_pexels_error = None  # Reset on success
        return data.get("videos", [])
    except HTTPError as e:
        if e.code in (401, 403):
            cf = _cloudflare_block_code(e)
            if cf:
                _last_pexels_error = "blocked"
                logger.error(
                    "Pexels request blocked by Cloudflare (HTTP %d, error code %s) — "
                    "NOT an API key problem; check HTTP_USER_AGENT in .env or a flagged IP",
                    e.code, cf)
            else:
                _last_pexels_error = "auth"
                logger.error("Pexels API key invalid or expired (HTTP %d) — check PEXELS_API_KEY in .env", e.code)
        else:
            _last_pexels_error = None
            logger.error("Pexels search failed for '%s': %s", query, e)
        return []
    except Exception as e:
        _last_pexels_error = None
        logger.error("Pexels search failed for '%s': %s", query, e)
        return []


def _find_best_file(files: list[dict], orientation: str = "landscape") -> dict | None:
    """Find the best video file matching orientation and quality.

    For landscape: prefer ~1920x1080
    For portrait: prefer ~1080x1920
    """
    candidates = []

    for f in files:
        w = f.get("width", 0)
        h = f.get("height", 0)

        if orientation == "landscape" and w >= h and w >= 1280:
            candidates.append(f)
        elif orientation == "portrait" and h >= w and h >= 1280:
            candidates.append(f)

    if not candidates and orientation == "portrait":
        # Fallback: many stock videos are landscape only
        for f in files:
            w = f.get("width", 0)
            if w >= 1080:
                candidates.append(f)

    if not candidates:
        return None

    # Prefer HD quality, then by resolution
    def sort_key(f):
        is_hd = 1 if f.get("quality") == "hd" else 0
        resolution = f.get("width", 0) * f.get("height", 0)
        return (is_hd, resolution)

    candidates.sort(key=sort_key, reverse=True)
    return candidates[0]


def _download_file(url: str, output_path: str, timeout: float = 120,
                   remaining=None) -> bool:
    """Download a file from URL to output_path.

    *remaining* (optional callable -> seconds left in a shared deadline) caps the
    socket timeout and aborts the download once the deadline is spent.
    """
    try:
        req = Request(url, headers={"User-Agent": config.HTTP_USER_AGENT})
        if remaining is not None:
            timeout = max(0.1, min(timeout, remaining()))
        with urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length", 0))
            downloaded = 0

            with open(output_path, "wb") as f:
                while True:
                    if remaining is not None and remaining() <= 0:
                        raise TimeoutError("shared time budget spent")
                    chunk = resp.read(1024 * 1024)  # 1MB chunks
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        pct = (downloaded / total) * 100
                        logger.debug("Download progress: %.0f%%", pct)

        size_mb = os.path.getsize(output_path) / (1024 * 1024)
        logger.info("Downloaded %.1f MB → %s", size_mb, output_path)
        return True

    except Exception as e:
        logger.error("Download failed: %s", e)
        if os.path.exists(output_path):
            os.remove(output_path)
        return False


# ---------------------------------------------------------------------------
# Drama scene clips (experiment "drama_bg_video")
# ---------------------------------------------------------------------------

# Separate cache + history so the AI channel's pool/anti-repeat log is untouched.
DRAMA_CLIP_CACHE_DIR = data_path(
    "cache/drama_clips",
    os.path.join(os.path.dirname(__file__), "assets", "backgrounds", "drama_clip_cache"))


def _drama_recent_file() -> str:
    return os.path.join(DRAMA_CLIP_CACHE_DIR, ".recent_drama_clips.json")


def _load_drama_recent() -> list[str]:
    try:
        with open(_drama_recent_file(), encoding="utf-8") as f:
            data = json.load(f)
        return [str(x) for x in data] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _record_drama_used(name: str, window: int) -> None:
    """Same anti-repeat scheme as _record_used (best-effort, capped window)."""
    recent = [n for n in _load_drama_recent() if n != name]
    recent.append(name)
    recent = recent[-max(1, window):]
    try:
        os.makedirs(DRAMA_CLIP_CACHE_DIR, exist_ok=True)
        with open(_drama_recent_file(), "w", encoding="utf-8") as f:
            json.dump(recent, f)
    except OSError as e:
        logger.debug("Could not persist drama clip history: %s", e)


def find_scene_clip(query: str, used_ids: set, state: dict) -> str | None:
    """Portrait Pexels clip for one drama scene's own *query*, or None.

    - never returns a clip id already in *used_ids* (per-video uniqueness; the
      chosen id is added), and prefers clips not in the recent-use history;
    - clips are cached by Pexels video id (cache hits cost no download);
    - *state* is shared across the video's scenes: ``downloads`` counts NEW
      download attempts against ``max_downloads`` (hard ceiling) and ``blocked``
      is set once the provider rejects the key so later scenes skip it.
    """
    if not query or not query.strip() or state.get("blocked"):
        return None
    if not config.PEXELS_API_KEY:
        return None
    remaining = state.get("remaining")  # optional shared-deadline callable
    if remaining is not None and remaining() <= 0:
        return None
    if remaining is not None:
        videos = _search_videos(query, per_page=5, orientation="portrait",
                                timeout=max(0.1, min(15, remaining())))
    else:
        videos = _search_videos(query, per_page=5, orientation="portrait")
    if _last_pexels_error in _FATAL_PEXELS_ERRORS:
        state["blocked"] = True
        logger.error("Pexels rejected drama clip search (%s) — photos from now on",
                     _last_pexels_error)
        return None
    recent = set(_load_drama_recent())
    fresh, repeats = [], []
    for video in videos or []:
        vid = video.get("id")
        if vid is None or vid in used_ids:
            continue
        name = f"pexels_{vid}_portrait.mp4"
        (repeats if name in recent else fresh).append((vid, name, video))
    max_downloads = state.get("max_downloads", config_drama.DRAMA_BG_VIDEO_MAX_DOWNLOADS)
    os.makedirs(DRAMA_CLIP_CACHE_DIR, exist_ok=True)
    for vid, name, video in fresh + repeats:
        path = os.path.join(DRAMA_CLIP_CACHE_DIR, name)
        if not os.path.exists(path):
            best = _find_best_file(video.get("video_files", []), orientation="portrait")
            if not best or not best.get("link"):
                continue
            if state.get("downloads", 0) >= max_downloads:
                continue  # ceiling reached: only cached candidates remain usable
            if remaining is not None and remaining() <= 0:
                return None  # budget spent: no further downloads
            state["downloads"] = state.get("downloads", 0) + 1
            if remaining is not None:
                ok = _download_file(best["link"], path, remaining=remaining)
            else:
                ok = _download_file(best["link"], path)
            if not ok:
                continue
        used_ids.add(vid)
        _record_drama_used(name, config.BG_RECENT_WINDOW)
        return path
    return None


def _spaced(items: list, n: int) -> list:
    """Up to *n* items spread evenly across *items* (first..last)."""
    if n <= 0 or not items:
        return []
    if len(items) <= n:
        return list(items)
    if n == 1:
        return [items[len(items) // 2]]
    step = (len(items) - 1) / (n - 1)
    return [items[round(i * step)] for i in range(n)]


def search_scene_candidates(queries: list[str], used_ids: set, state: dict,
                            limit: int = 12, frames: int = 3) -> list[dict]:
    """Candidate portrait clips for one scene from up to 3 search phrases.

    Results are interleaved across the phrases (so every phrase contributes),
    de-duplicated by Pexels id (the same clip found by two phrases counts once),
    and clips already used in this video are skipped. Each candidate is
    ``{"id", "name", "duration", "frames": [still urls], "video": raw}``; nothing
    is downloaded here. Never raises; [] on any provider problem.
    """
    queries = [q for q in (queries or []) if q and q.strip()]
    if not queries or state.get("blocked") or not config.PEXELS_API_KEY:
        return []
    remaining = state.get("remaining")
    per_page = min(80, -(-limit // len(queries)) + 1)
    lists = []
    for query in queries:
        if remaining is not None and remaining() <= 0:
            break
        try:
            if remaining is not None:
                videos = _search_videos(query, per_page=per_page, orientation="portrait",
                                        timeout=max(0.1, min(15, remaining())))
            else:
                videos = _search_videos(query, per_page=per_page, orientation="portrait")
        except Exception as e:  # noqa: BLE001
            logger.warning("Drama clip search failed for '%s': %s", query, e)
            continue
        if _last_pexels_error in _FATAL_PEXELS_ERRORS:
            state["blocked"] = True
            logger.error("Pexels rejected drama clip search (%s) — photos from now on",
                         _last_pexels_error)
            return []
        lists.append([v for v in (videos or []) if isinstance(v, dict)])
    seen: set = set()
    out: list[dict] = []
    for rank in range(max((len(v) for v in lists), default=0)):
        for videos in lists:
            if rank >= len(videos) or len(out) >= limit:
                continue
            video = videos[rank]
            vid = video.get("id")
            if vid is None or vid in used_ids or vid in seen:
                continue
            seen.add(vid)
            pics = [p.get("picture") for p in (video.get("video_pictures") or [])
                    if isinstance(p, dict) and p.get("picture")]
            if not pics and video.get("image"):
                pics = [video["image"]]
            try:
                duration = float(video.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0.0
            out.append({"id": vid, "name": f"pexels_{vid}_portrait.mp4",
                        "duration": duration, "frames": _spaced(pics, frames),
                        "video": video})
    return out


def recent_drama_clip_names() -> set:
    """Basenames of recently used drama clips (anti-repeat history)."""
    return set(_load_drama_recent())


def download_scene_candidate(cand: dict, state: dict) -> str | None:
    """Cached-or-downloaded file for a chosen candidate; None on any failure.

    Honours the per-video download ceiling and the shared deadline, and records
    the clip in the recent-use history only once it is available.
    """
    name = cand["name"]
    path = os.path.join(DRAMA_CLIP_CACHE_DIR, name)
    remaining = state.get("remaining")
    if not os.path.exists(path):
        best = _find_best_file(cand["video"].get("video_files", []), orientation="portrait")
        if not best or not best.get("link"):
            return None
        if state.get("downloads", 0) >= state.get(
                "max_downloads", config_drama.DRAMA_BG_VIDEO_MAX_DOWNLOADS):
            return None
        if remaining is not None and remaining() <= 0:
            return None
        os.makedirs(DRAMA_CLIP_CACHE_DIR, exist_ok=True)
        state["downloads"] = state.get("downloads", 0) + 1
        ok = (_download_file(best["link"], path, remaining=remaining)
              if remaining is not None else _download_file(best["link"], path))
        if not ok:
            return None
    _record_drama_used(name, config.BG_RECENT_WINDOW)
    return path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if not config.PEXELS_API_KEY:
        print("Set PEXELS_API_KEY in .env first!")
        print("Get your free API key at: https://www.pexels.com/api/")
    else:
        print("Downloading background videos from Pexels...")
        success = download_backgrounds()
        print("Done!" if success else "Failed — check logs")
