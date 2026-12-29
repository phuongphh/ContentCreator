from __future__ import annotations

"""
Arctic Shift drama collector: high-upvote Reddit stories from the public
Arctic Shift archive API (no key). Per-subreddit resumable cursor stored in
pipeline_state. Any network/HTTP/JSON failure = skip that subreddit today.

When the whole service is down, the collector remembers it (`arctic_outage_since`)
and the daily run sends one cheap probe instead of collecting, until it answers
again (`check_recovery`).

Manual:
    python -m collectors.arctic_drama_collector [--subreddit X] [--limit N]
    python -m collectors.arctic_drama_collector enrich [--apply]
"""

import argparse
import json
import logging
import re
import time
from datetime import date, datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
from storage.stories import (
    DuplicateStoryError, dedupe_check, insert_story, update_status,
)
from storage.database import get_connection
from storage.pipeline_state import get_int, get_state, set_int, set_state
from collectors.hf_drama_importer import _compose_raw_content

logger = logging.getLogger(__name__)

_POST_FIELDS = "id,title,selftext,score,created_utc,num_comments,over_18"
_REMOVED = {"", "[removed]", "[deleted]"}
_MIN_COMMENT_CHARS = 40
_ID_RE = re.compile(r"/comments/([A-Za-z0-9]+)(?:/|$)")
_OUTAGE_KEY = "arctic_outage_since"  # ISO date, "" = working


class ArcticFetchError(Exception):
    """Network/HTTP/JSON failure talking to Arctic Shift.

    `outage` is False when the service answered but refused the request (4xx):
    waiting does not fix that, so it must stay a visible error.
    """

    def __init__(self, message: str, outage: bool = True):
        super().__init__(message)
        self.outage = outage


class ArcticOutageError(RuntimeError):
    """The whole service is down and the outage has been recorded."""


def _is_outage(e: Exception) -> bool:
    if isinstance(e, HTTPError):
        return not 400 <= e.code < 500 or e.code in (408, 429)
    return True


def _get(path: str, params: dict) -> dict:
    url = f"{config.ARCTIC_BASE_URL}{path}?{urlencode(params)}"
    req = Request(url)
    req.add_header("User-Agent", config.ARCTIC_USER_AGENT)
    req.add_header("Accept", "application/json")
    try:
        with urlopen(req, timeout=config.ARCTIC_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as e:
        raise ArcticFetchError(f"{path}: {e}", outage=_is_outage(e)) from e
    if not isinstance(data, dict):
        raise ArcticFetchError(f"{path}: unexpected JSON shape")
    return data


def _start_epoch() -> int:
    try:
        dt = datetime.strptime(config.ARCTIC_START_DATE, "%Y-%m-%d")
        return int(dt.replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return 0


def fetch_posts(subreddit: str, after: int, before: int) -> list[dict]:
    data = _get("/api/posts/search", {
        "subreddit": subreddit, "after": after, "before": before,
        "limit": 100, "sort": "asc", "fields": _POST_FIELDS,
    })
    posts = data.get("data")
    if not isinstance(posts, list):
        raise ArcticFetchError("posts/search: missing data list")
    return posts


def fetch_top_comments(post_id: str) -> list[str]:
    """Top-level, non-deleted, long enough comments by score. [] on any error."""
    try:
        data = _get("/api/comments/search", {
            "link_id": post_id, "limit": 100,
            "fields": "id,body,score,parent_id",
        })
    except ArcticFetchError as e:
        logger.warning("Arctic comments failed for %s (non-fatal): %s", post_id, e)
        return []
    items = data.get("data")
    if not isinstance(items, list):
        return []
    good = []
    for c in items:
        if not isinstance(c, dict):
            continue
        if not str(c.get("parent_id") or "").startswith("t3_"):
            continue
        body = str(c.get("body") or "").strip()
        if body in _REMOVED or len(body) < _MIN_COMMENT_CHARS:
            continue
        try:
            score = int(c.get("score") or 0)
        except (TypeError, ValueError):
            score = 0
        good.append((score, body))
    good.sort(key=lambda x: x[0], reverse=True)
    return [b for _, b in good[:config.ARCTIC_TOP_COMMENTS]]


def _qualifies(post: dict) -> bool:
    if post.get("over_18"):
        return False
    body = str(post.get("selftext") or "").strip()
    if body in _REMOVED:
        return False
    if not (config.ARCTIC_MIN_BODY_CHARS <= len(body) <= config.ARCTIC_MAX_BODY_CHARS):
        return False
    try:
        score = int(post.get("score") or 0)
    except (TypeError, ValueError):
        return False
    return score >= config.DRAMA_MIN_SOURCE_SCORE


def _store_post(subreddit: str, post: dict) -> bool:
    pid = str(post.get("id") or "")
    if not pid:
        return False
    source_id = f"reddit_{pid}"
    body = str(post.get("selftext") or "").strip()
    if dedupe_check(source_id, content=body):
        return False
    comments = fetch_top_comments(pid)
    metadata = {
        "subreddit": subreddit,
        "url": f"https://www.reddit.com/comments/{pid}",
        "created_utc": post.get("created_utc"),
        "num_comments": post.get("num_comments"),
        "top_comments": comments,
    }
    try:
        insert_story(
            source="arctic", source_id=source_id,
            raw_content=_compose_raw_content(body, comments),
            track="drama", title=str(post.get("title") or "").strip() or None,
            metadata=metadata, dedupe_text=body,
            source_score=int(post.get("score") or 0),
        )
    except DuplicateStoryError:
        return False
    return True


def collect_subreddit(subreddit: str, limit: int | None = None) -> int:
    """Collect one subreddit. Raises ArcticFetchError on fetch failure
    (cursor stays at the last successfully examined post)."""
    limit = config.ARCTIC_DAILY_LIMIT if limit is None else limit
    key = f"arctic_cursor:{subreddit}"
    cursor = get_int(key, _start_epoch())
    before = int(time.time()) - config.ARCTIC_SETTLE_DAYS * 86400
    imported = 0
    for _ in range(config.ARCTIC_MAX_PAGES):
        if imported >= limit or cursor >= before:
            break
        posts = fetch_posts(subreddit, cursor, before)
        if not posts:
            break
        for post in posts:
            if imported >= limit:
                break
            if _qualifies(post) and _store_post(subreddit, post):
                imported += 1
            try:
                created = int(float(post.get("created_utc")))
            except (TypeError, ValueError):
                continue
            if created > cursor:
                cursor = created
                set_int(key, cursor)
        if len(posts) < 100:
            break
    logger.info("Arctic r/%s: %d new stories", subreddit, imported)
    return imported


def check_recovery() -> str | None:
    """One cheap request, sent only while an outage is recorded. A subreddit
    that answers with no posts hands over to the next one.

    None = no outage recorded (collect as usual); "down" = still down;
    "recovered" = real posts came back, outage cleared. Raises ArcticFetchError
    when the service answers but refuses the request.
    """
    if not config.ARCTIC_ENABLED or not config.ARCTIC_SUBREDDITS:
        return None
    since = get_state(_OUTAGE_KEY)
    if not since:
        return None
    for sub in config.ARCTIC_SUBREDDITS:
        try:
            data = _get("/api/posts/search", {
                "subreddit": sub, "after": _start_epoch(),
                "before": int(time.time()) - config.ARCTIC_SETTLE_DAYS * 86400,
                "limit": 1, "sort": "asc", "fields": _POST_FIELDS,
            })
        except ArcticFetchError as e:
            if not e.outage:
                raise
            logger.info("Arctic still down (since %s): %s", since, e)
            return "down"
        if isinstance(data.get("data"), list) and data["data"]:
            set_state(_OUTAGE_KEY, "")
            logger.info("Arctic works again (was down since %s)", since)
            return "recovered"
    # Every subreddit empty: an empty archive is not a recovery.
    logger.info("Arctic answers but returns no posts (down since %s)", since)
    return "down"


def collect_all_arctic(only_subreddit: str | None = None, limit: int | None = None) -> int:
    if not config.ARCTIC_ENABLED:
        logger.info("Arctic collector disabled (ARCTIC_ENABLED=0)")
        return 0
    subs = [only_subreddit] if only_subreddit else list(config.ARCTIC_SUBREDDITS)
    total = 0
    ok = 0
    outages = 0
    errors = []
    for sub in subs:
        try:
            total += collect_subreddit(sub, limit)
            ok += 1
        except ArcticFetchError as e:
            logger.warning("Arctic r/%s skipped today: %s", sub, e)
            errors.append(f"{sub}: {e}")
            outages += e.outage
        except Exception as e:
            logger.warning("Arctic r/%s unexpected error, skipped: %s", sub, e)
            errors.append(f"{sub}: {e}")
    if subs and ok == 0:
        message = "Arctic: every subreddit failed: " + "; ".join(errors)
        # One hand-picked subreddit failing says nothing about the service.
        if outages == len(subs) and not only_subreddit:
            set_state(_OUTAGE_KEY, get_state(_OUTAGE_KEY) or date.today().isoformat())
            raise ArcticOutageError(message)
        raise RuntimeError(message)
    if ok:
        if get_state(_OUTAGE_KEY):
            set_state(_OUTAGE_KEY, "")
        try:
            from storage.collector_health import record_success
            record_success("arctic")
        except Exception as e:
            logger.warning("record_success(arctic) failed (non-fatal): %s", e)
    return total


def fetch_scores(ids: list[str]) -> dict[str, int]:
    """{post id: score} for ids, in batches of 500."""
    scores: dict[str, int] = {}
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        data = _get("/api/posts/ids", {"ids": ",".join(batch), "fields": "id,score,num_comments"})
        for item in data.get("data") or []:
            if isinstance(item, dict) and item.get("id") is not None:
                try:
                    scores[str(item["id"])] = int(item.get("score") or 0)
                except (TypeError, ValueError):
                    continue
    return scores


def enrich_gsheet_scores(apply: bool = False) -> dict:
    """Fill source_score for gsheet stories with a reddit url; release parked
    stories that now meet the threshold back to pending."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT id, status, metadata FROM stories "
            "WHERE source = 'gsheet' AND source_score IS NULL"
        ).fetchall()
    finally:
        conn.close()
    by_id: dict[str, list[tuple[int, str]]] = {}
    for row in rows:
        try:
            meta = json.loads(row["metadata"] or "{}")
        except (ValueError, TypeError):
            continue
        url = meta.get("url") if isinstance(meta, dict) else None
        m = _ID_RE.search(str(url or ""))
        if m:
            by_id.setdefault(m.group(1), []).append((row["id"], row["status"]))
    report = {"looked_up": 0, "scored": 0, "released": 0}
    if not by_id:
        return report
    scores = fetch_scores(list(by_id))
    report["looked_up"] = len(by_id)
    for pid, stories in by_id.items():
        if pid not in scores:
            continue
        score = scores[pid]
        for story_id, status in stories:
            report["scored"] += 1
            release = status == "parked" and score >= config.DRAMA_MIN_SOURCE_SCORE
            if release:
                report["released"] += 1
            if not apply:
                continue
            if release:
                update_status(story_id, "pending", source_score=score,
                              rubric_score=None, rewritten_content=None)
            else:
                conn = get_connection()
                try:
                    conn.execute("UPDATE stories SET source_score = ? WHERE id = ?",
                                 (score, story_id))
                    conn.commit()
                finally:
                    conn.close()
    return report


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Arctic Shift drama collector")
    parser.add_argument("command", nargs="?", default="collect", choices=["collect", "enrich"])
    parser.add_argument("--subreddit", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from storage.database import init_db
    from storage.migrate import migrate_up
    init_db()
    migrate_up()
    if args.command == "enrich":
        rep = enrich_gsheet_scores(apply=args.apply)
        print(rep, "(applied)" if args.apply else "(dry run; use --apply)")
    else:
        print("New stories:", collect_all_arctic(args.subreddit, args.limit))
