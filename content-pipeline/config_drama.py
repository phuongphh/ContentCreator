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

# --- Drama video-clip background experiment ("drama_bg_video") ---
# Opt-in, default OFF (current photo behaviour unchanged). When ON, videos
# alternate by local (Asia/Ho_Chi_Minh) day-of-month: even = "clip" arm (Pexels
# portrait stock clip per scene, from that beat's own search phrase), odd =
# "photo" arm. Every clip scene falls back to the photo path on any failure.
DRAMA_BG_VIDEO_ENABLED = os.getenv("DRAMA_BG_VIDEO_ENABLED", "0") == "1"
# Hard ceiling of NEW clip downloads per video (cache hits are free).
DRAMA_BG_VIDEO_MAX_DOWNLOADS = max(0, int(os.getenv("DRAMA_BG_VIDEO_MAX_DOWNLOADS", "5")))
# Wall-clock budget for all clip lookup/download/render work in one video; once
# spent, remaining scenes use photos. Kept under the 120 s allowed overhead.
DRAMA_BG_VIDEO_TIME_BUDGET_SECONDS = float(os.getenv("DRAMA_BG_VIDEO_TIME_BUDGET_SECONDS", "90"))
