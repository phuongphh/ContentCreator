import os

import config  # noqa: F401  (ensures .env is loaded)

# Drama channel writer v3 (5 beats, critic pass). Off = legacy writing behaviour.
DRAMA_V3_ENABLED = os.getenv("DRAMA_V3_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
DRAMA_V3_CRITIC_MODEL = os.getenv(
    "DRAMA_V3_CRITIC_MODEL", getattr(config, "HAIKU_MODEL", "claude-haiku-4-5"))
# Drop threshold on the average of the four critic scores. 0 = off (never drop for scores).
DRAMA_V3_DROP_THRESHOLD = float(os.getenv("DRAMA_V3_DROP_THRESHOLD", "0"))
DRAMA_V3_MAX_TOKENS = int(os.getenv("DRAMA_V3_MAX_TOKENS", "3000"))
DRAMA_V3_CRITIC_MAX_TOKENS = int(os.getenv("DRAMA_V3_CRITIC_MAX_TOKENS", "600"))

# --- Weekday category plan + per-story narrative style (part B) ---
# One switch, default OFF. Off = rotation of narrative styles and style-based
# script stock exactly as before. On = each upcoming YouTube slot picks the
# highest-scored written script of that weekday's category, scripts are written
# per category stock, and each story is told in the style the scorer suggested.
DRAMA_CATEGORY_PLAN_ENABLED = os.getenv(
    "DRAMA_CATEGORY_PLAN_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
# Weekday → category (Vietnam time). Env override, e.g.
# "mon=tinh_cam,tue=gia_dinh,wed=tra_dua,thu=cong_so,fri=ai_sai,sat=gia_dinh,sun=tinh_cam"
DRAMA_CATEGORY_WEEKLY_DEFAULT = (
    "mon=tinh_cam,tue=gia_dinh,wed=tra_dua,thu=cong_so,fri=ai_sai,sat=gia_dinh,sun=tinh_cam")
DRAMA_CATEGORY_WEEKLY = os.getenv(
    "DRAMA_CATEGORY_WEEKLY", DRAMA_CATEGORY_WEEKLY_DEFAULT)
# Written-but-unproduced scripts wanted per scheduled category.
DRAMA_CATEGORY_STOCK_MIN = int(os.getenv("DRAMA_CATEGORY_STOCK_MIN", "2"))

# --- Multi-part stories (2-3 consecutive videos) ---
# One switch, default OFF. Off = every story is written and rendered as one part,
# exactly as before. On = a story whose quality score is >= the threshold AND whose
# scorer-suggested part count is 2 or 3 is told as that many narrative videos.
DRAMA_MULTIPART_ENABLED = os.getenv(
    "DRAMA_MULTIPART_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
# Owner-approved Shorts covers for NEW drama YouTube videos (publisher/drama_cover.py).
# OFF (default) = no cover rendering/queueing, no Telegram notice, no extra YouTube
# requests. Turning it on never backfills videos already published or queued: only
# videos queued while the flag is on are eligible.
DRAMA_COVER_ENABLED = os.getenv(
    "DRAMA_COVER_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
DRAMA_MULTIPART_MIN_SCORE = float(os.getenv("DRAMA_MULTIPART_MIN_SCORE", "80"))
# Max words of the cliffhanger sentence that ends every non-final part.
DRAMA_MULTIPART_CLIFFHANGER_MAX_WORDS = int(
    os.getenv("DRAMA_MULTIPART_CLIFFHANGER_MAX_WORDS", "20"))
# Spoken after the cliffhanger of every non-final part.
DRAMA_MULTIPART_TEASER = os.getenv(
    "DRAMA_MULTIPART_TEASER", "Phần tiếp theo ngày mai, follow để không bỏ lỡ.")

# --- Drama video-clip background experiment ("drama_bg_video") ---
# Opt-in, default OFF (current photo behaviour unchanged). When ON, videos
# alternate by local (Asia/Ho_Chi_Minh) day-of-month: even = "clip" arm (Pexels
# portrait stock clip per scene, from that beat's own search phrase), odd =
# "photo" arm. Every clip scene falls back to the photo path on any failure.
DRAMA_BG_VIDEO_ENABLED = os.getenv("DRAMA_BG_VIDEO_ENABLED", "0") == "1"
# Hard ceiling of NEW clip downloads per video (cache hits are free).
DRAMA_BG_VIDEO_MAX_DOWNLOADS = max(0, int(os.getenv("DRAMA_BG_VIDEO_MAX_DOWNLOADS", "10")))
# Wall-clock budget for all clip lookup/download/render work in one video; once
# spent, remaining scenes use photos. Kept under the 120 s allowed overhead.
DRAMA_BG_VIDEO_TIME_BUDGET_SECONDS = float(os.getenv("DRAMA_BG_VIDEO_TIME_BUDGET_SECONDS", "90"))
# Clip curation (look at stills before choosing): candidates per scene, stills
# per candidate, minimum score (0-10), and the per-video scoring cost target.
DRAMA_BG_VIDEO_CANDIDATES = max(1, int(os.getenv("DRAMA_BG_VIDEO_CANDIDATES", "12")))
DRAMA_BG_VIDEO_FRAMES = max(1, int(os.getenv("DRAMA_BG_VIDEO_FRAMES", "3")))
DRAMA_BG_VIDEO_MIN_SCORE = float(os.getenv("DRAMA_BG_VIDEO_MIN_SCORE", "6"))
DRAMA_BG_VIDEO_SCORING_BUDGET_USD = float(os.getenv("DRAMA_BG_VIDEO_SCORING_BUDGET_USD", "0.02"))
# Token estimate per shrunk still, used to refuse a scoring call that would
# overshoot the budget (prices come from analytics/pricing.py).
DRAMA_BG_VIDEO_TOKENS_PER_IMAGE = int(os.getenv("DRAMA_BG_VIDEO_TOKENS_PER_IMAGE", "350"))
