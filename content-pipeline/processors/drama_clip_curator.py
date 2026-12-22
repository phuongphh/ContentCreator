from __future__ import annotations

"""Clip curation for the drama "clip background" experiment (drama_bg_video).

Per scene: gather ~10-15 portrait stock clips from up to 3 search phrases, show
a cheap model (Haiku) a few stills per clip plus the scene text, and keep only
clips that fit the scene. The three hard-reject questions (clear face? someone
smiling / looking at the camera? mood contradicts the scene?) are answered
separately and ANY "yes" rejects the clip whatever its score. Dark clips are not
rejected for being dark. A long scene is covered by 2-3 different passing clips
and only repeats one when no further passing clip exists. A clip is never
reused in the same video, recently used clips rank last, and every failure
(provider, model, malformed reply, deadline, cost cap) means "no clip" so the
caller uses its photo path. Nothing here raises to the caller.
"""

import base64
import io
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.request import Request, urlopen

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
import config_drama

logger = logging.getLogger(__name__)

MAX_CLIPS_PER_SCENE = 3
MIN_CLIP_SECONDS = 2.0
# 360x640 = 13x23 patches of 28 px = 299 image tokens (config: 350 per still).
STILL_MAX_SIZE = (360, 640)
STILL_FETCH_SECONDS = 8.0
MAX_STILL_BYTES = 10 * 1024 * 1024
# Reply size per clip. A verdict with a Vietnamese reason took ~100-110 tokens on
# real clips, so the ceiling is far above that: a reply cut mid-JSON loses the
# whole scene, while unused tokens cost nothing.
REPLY_TOKENS_PER_CLIP = 110
MAX_REPLY_TOKENS_PER_CLIP = 300
REPORT_SUFFIX = ".bg_report.json"

# The three independent reject questions (JSON key -> meaning).
REJECT_FLAGS = ("face_visible", "smiling_or_looking_at_camera", "mood_conflict")

_TRUE = {"true", "yes", "có", "co"}
_FALSE = {"false", "no", "không", "khong"}


def _flag(value):
    """True/False for a clear yes/no answer, None when missing or garbled."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUE:
            return True
        if v in _FALSE:
            return False
    return None


def parse_verdicts(text: str, valid_ids) -> dict:
    """{clip id: {"score", "flags": {name: bool}, "reason"}} from a model reply.

    Entries that are malformed (unknown id, score not a number in 0-10, any flag
    missing or not yes/no) are omitted, so they can never be chosen. A reply
    that is not the expected JSON yields {}.
    """
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        return {}
    try:
        data = json.loads(match.group())
    except ValueError:
        return {}
    rows = data.get("clips") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {}
    by_str = {str(i): i for i in valid_ids}
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = by_str.get(str(row.get("id")))
        score = row.get("score")
        if cid is None or isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        if not 0 <= score <= 10:
            continue
        flags = {name: _flag(row.get(name)) for name in REJECT_FLAGS}
        if any(v is None for v in flags.values()):
            continue
        out[cid] = {"score": float(score), "flags": flags,
                    "reason": str(row.get("reason") or "")[:200]}
    return out


def is_eligible(verdict: dict | None, min_score: float) -> bool:
    """Passing = score high enough AND none of the three flags set."""
    if not verdict:
        return False
    if any(verdict["flags"].values()):
        return False
    return verdict["score"] >= min_score


def build_prompt(context: str, queries: list[str]) -> str:
    from processors.prompt_loader import load_prompt, render
    return render(load_prompt("drama", "clip_scorer", version="v2"),
                  CONTEXT=context or "(không có mô tả; dựa vào cụm tìm)",
                  QUERIES="; ".join(queries))


def _usd(input_tokens: int, output_tokens: int) -> float:
    """USD at the shared price table's rate for the scoring model."""
    from analytics.pricing import cost_usd
    cost = cost_usd(config.HAIKU_MODEL, input_tokens, output_tokens)
    if cost is None:  # model missing from the table: assume a more expensive Haiku
        cost = cost_usd("claude-haiku-4-5", input_tokens, output_tokens)
    return cost


def estimate_cost(n_clips: int, frames_per_clip: int, prompt_chars: int = 900) -> float:
    """Upper-ish USD estimate of scoring *n_clips* in one call."""
    in_tokens = n_clips * frames_per_clip * config_drama.DRAMA_BG_VIDEO_TOKENS_PER_IMAGE
    in_tokens += prompt_chars // 3 + 20 * n_clips
    return _usd(in_tokens, REPLY_TOKENS_PER_CLIP * n_clips + 30)


def _shrink_still(raw: bytes) -> str:
    """Base64 JPEG no larger than STILL_MAX_SIZE."""
    from PIL import Image
    with Image.open(io.BytesIO(raw)) as img:
        img = img.convert("RGB")
        img.thumbnail(STILL_MAX_SIZE)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=80)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _fetch_still(url: str, timeout: float) -> str | None:
    try:
        req = Request(url, headers={"User-Agent": config.HTTP_USER_AGENT})
        with urlopen(req, timeout=timeout) as resp:
            return _shrink_still(resp.read(MAX_STILL_BYTES))
    except Exception as e:  # noqa: BLE001 - one missing still is not fatal
        logger.debug("Clip still unavailable (%s): %s", url, e)
        return None


def load_stills(cands: list[dict], timeout: float) -> dict:
    """{clip id: [small base64 JPEG, ...]}, fetched in parallel within *timeout*.

    Stills are shrunk here rather than passed by URL: Claude bills an image by
    its size, and a full 1080x1920 still costs about nine times a shrunk one,
    which would put 36 stills far over the per-video cost target.
    """
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        jobs = [(c["id"], pool.submit(_fetch_still, url, timeout))
                for c in cands for url in c["frames"]]
        wait([job for _, job in jobs], timeout=timeout)
        out: dict = {}
        for cid, job in jobs:
            data = job.result() if job.done() else None
            if data:
                out.setdefault(cid, []).append(data)
        return out
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def haiku_scorer(cands: list[dict], context: str, queries: list[str],
                 timeout: float) -> tuple[str, float | None]:
    """One Haiku call over every candidate's stills -> (reply text, USD cost)."""
    import anthropic
    import claude_compat

    start = time.monotonic()
    stills = load_stills(cands, min(STILL_FETCH_SECONDS, timeout / 2))
    if not stills:
        raise RuntimeError("no clip still could be loaded")
    content = [{"type": "text", "text": build_prompt(context, queries)}]
    for c in cands:
        if c["id"] not in stills:
            continue  # not shown, so it gets no verdict and cannot be chosen
        content.append({"type": "text", "text": f"Clip id={c['id']}:"})
        for data in stills[c["id"]]:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg", "data": data}})
    model = config.HAIKU_MODEL
    # No SDK retries: each retry would get the full timeout and overrun the
    # shared per-video deadline.
    client = anthropic.Anthropic(
        api_key=config.ANTHROPIC_API_KEY,
        timeout=max(1.0, timeout - (time.monotonic() - start)), max_retries=0)
    message = client.messages.create(
        model=model,
        **claude_compat.request_options(model),
        max_tokens=MAX_REPLY_TOKENS_PER_CLIP * len(cands) + 300,
        messages=[{"role": "user", "content": content}],
    )
    if getattr(message, "stop_reason", None) == "max_tokens":
        logger.warning("Clip scoring reply was cut at max_tokens (%d clips)", len(cands))
    try:
        from processors.ai_usage import log_token_usage
        log_token_usage("drama_clip_curator", None, message, ref_type=None)
    except Exception:  # noqa: BLE001 - accounting must never break the photo fallback
        logger.warning("clip scoring usage logging failed", exc_info=True)
    try:
        cost = _usd(message.usage.input_tokens, message.usage.output_tokens)
    except Exception:  # noqa: BLE001
        cost = None
    return claude_compat.reply_text(message), cost


class ClipCurator:
    """Per-video curation state: used clips, spent scoring cost, deadline."""

    def __init__(self, state: dict, searcher=None, scorer=None, downloader=None,
                 probe=None, recent=None, min_score=None, budget_usd=None,
                 limit=None, frames=None):
        self.state = state
        self.used_ids: set = set()
        self.spent = 0.0
        self.calls = 0
        self.searcher = searcher
        self.scorer = scorer or haiku_scorer
        self.downloader = downloader
        self.probe = probe
        self.recent = recent
        self.min_score = (config_drama.DRAMA_BG_VIDEO_MIN_SCORE
                          if min_score is None else min_score)
        self.budget = (config_drama.DRAMA_BG_VIDEO_SCORING_BUDGET_USD
                       if budget_usd is None else budget_usd)
        self.limit = limit or config_drama.DRAMA_BG_VIDEO_CANDIDATES
        self.frames = frames or config_drama.DRAMA_BG_VIDEO_FRAMES

    def _left(self) -> float:
        remaining = self.state.get("remaining")
        return remaining() if remaining is not None else float("inf")

    def _lazy(self):
        if self.searcher is None or self.downloader is None or self.recent is None:
            from video import pexels_downloader as pd
            self.searcher = self.searcher or pd.search_scene_candidates
            self.downloader = self.downloader or pd.download_scene_candidate
            if self.recent is None:
                self.recent = pd.recent_drama_clip_names
        if self.probe is None:
            from video.pexels_downloader import get_video_duration
            self.probe = get_video_duration

    def curate_scene(self, queries: list[str], context: str, duration: float) -> dict:
        """{"clips": [{"id","path","score","reason","duration"}], "reason": str}.

        Empty "clips" means the scene should use its photo background.
        """
        try:
            return self._curate(queries, context, duration)
        except Exception as e:  # noqa: BLE001 - never break the video
            logger.warning("Clip curation failed (%s) — scene uses photo", e)
            return {"clips": [], "reason": f"error: {type(e).__name__}"}

    def _curate(self, queries, context, duration) -> dict:
        queries = [q for q in (queries or []) if q]
        if not queries:
            return {"clips": [], "reason": "no search phrase"}
        if self.state.get("blocked"):
            return {"clips": [], "reason": "stock provider blocked"}
        if self._left() <= 0:
            return {"clips": [], "reason": "time budget spent"}
        self._lazy()
        cands = self.searcher(queries, self.used_ids, self.state,
                              limit=self.limit, frames=self.frames)
        cands = [c for c in cands if c.get("frames")]
        if not cands:
            return {"clips": [], "reason": "no candidates"}
        # Cost cap: keep only as many (best-ranked) candidates as still fit.
        room = self.budget - self.spent
        while cands and estimate_cost(len(cands), self.frames) > room:
            cands = cands[:-1]
        if not cands:
            return {"clips": [], "reason": "scoring budget spent"}
        left = self._left()
        if left <= 0:
            return {"clips": [], "reason": "time budget spent"}
        self.calls += 1
        reply, cost = self.scorer(cands, context, queries, min(30.0, left))
        self.spent += cost if isinstance(cost, (int, float)) else estimate_cost(
            len(cands), self.frames)
        verdicts = parse_verdicts(reply, [c["id"] for c in cands])
        if not verdicts:
            return {"clips": [], "reason": "unusable scoring reply"}
        recent = self.recent() or set()
        passing = [c for c in cands if is_eligible(verdicts.get(c["id"]), self.min_score)]
        if not passing:
            return {"clips": [], "reason": "no candidate passed"}
        passing.sort(key=lambda c: (c["name"] in recent, -verdicts[c["id"]]["score"]))
        picked, covered = [], 0.0
        for c in passing:
            if covered >= duration or len(picked) >= MAX_CLIPS_PER_SCENE:
                break
            if self._left() <= 0:
                break
            path = self.downloader(c, self.state)
            if not path:
                continue
            length = self.probe(path)
            if not length or length < MIN_CLIP_SECONDS:
                continue
            v = verdicts[c["id"]]
            picked.append({"id": c["id"], "path": path, "score": v["score"],
                           "reason": v["reason"], "duration": length})
            covered += length
        if not picked:
            return {"clips": [], "reason": "no passing clip available"}
        for p in picked:
            self.used_ids.add(p["id"])
        return {"clips": picked, "reason": "ok" if covered >= duration
                else "passing clips exhausted — last clip repeats"}


def summarize_report(report: dict) -> dict:
    """Fill the video-level counts from the per-scene entries (idempotent)."""
    scenes = report.get("scenes") or []
    report["scenes_total"] = len(scenes)
    report["clip_scenes"] = sum(1 for s in scenes if s.get("source") == "clip")
    return report


def report_path(video_path: str) -> str:
    return video_path + REPORT_SUFFIX


def save_report(video_path: str, report: dict) -> None:
    """Best-effort persist next to the video."""
    try:
        with open(report_path(video_path), "w", encoding="utf-8") as f:
            json.dump(summarize_report(report), f, ensure_ascii=False)
    except OSError as e:
        logger.warning("Could not save clip report: %s", e)


def load_report(video_path: str | None) -> dict | None:
    if not video_path:
        return None
    try:
        with open(report_path(video_path), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
