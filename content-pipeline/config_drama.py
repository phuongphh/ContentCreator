import os

import config  # noqa: F401  (ensures .env is loaded)

# Drama channel writer v3 (5 beats, critic pass). Off = legacy writing behaviour.
DRAMA_V3_ENABLED = os.getenv("DRAMA_V3_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
DRAMA_V3_CRITIC_MODEL = os.getenv(
    "DRAMA_V3_CRITIC_MODEL", getattr(config, "HAIKU_MODEL", "claude-haiku-4-5"))
DRAMA_V3_MIN_SCORE = float(os.getenv("DRAMA_V3_MIN_SCORE", "7"))
# Drop threshold on the average of the four critic scores. 0 = off (never drop for scores).
DRAMA_V3_DROP_THRESHOLD = float(os.getenv("DRAMA_V3_DROP_THRESHOLD", "0"))
DRAMA_V3_MIN_WORDS = int(os.getenv("DRAMA_V3_MIN_WORDS", "160"))
DRAMA_V3_MAX_WORDS = int(os.getenv("DRAMA_V3_MAX_WORDS", "240"))
DRAMA_V3_MAX_TOKENS = int(os.getenv("DRAMA_V3_MAX_TOKENS", "3000"))
DRAMA_V3_CRITIC_MAX_TOKENS = int(os.getenv("DRAMA_V3_CRITIC_MAX_TOKENS", "600"))
