"""Structure test for .env.example."""
from __future__ import annotations

import os
import unittest

PATH = os.path.join(os.path.dirname(__file__), "..", ".env.example")
TECHNICAL = ("TIMEOUT", "RETRIES", "RETRY", "MAXRATE", "MAX_BYTES", "_URL=http", "INTERVAL")


class TestEnvExample(unittest.TestCase):
    def setUp(self):
        with open(PATH, encoding="utf-8") as f:
            self.lines = f.read().splitlines()

    def test_three_sections(self):
        sections = [l for l in self.lines if l.startswith("# =====")]
        self.assertEqual(len(sections), 3)

    def test_comment_above_each_variable_no_inline(self):
        for i, line in enumerate(self.lines):
            if line and not line.startswith("#"):
                self.assertNotIn(" #", line)
                self.assertTrue(self.lines[i - 1].startswith("#"), line)
                self.assertFalse(self.lines[i - 1].startswith("# ====="), line)

    def test_no_removed_or_technical_params(self):
        text = "\n".join(self.lines)
        for name in ("REDDIT_", "LEMMY_QA_", "TWITTER_BEARER_TOKEN", "PRODUCTHUNT",
                     "TIKTOK_ACCESS_TOKEN", "TIKTOK_TOKEN=", "TIKTOK_OPEN_ID", "COMPOSER_ENGINE", "HF_DRAMA_DAILY_MODE"):
            self.assertNotIn(name, text)
        for frag in TECHNICAL:
            for line in self.lines:
                if line and not line.startswith("#"):
                    self.assertNotIn(frag, line)


if __name__ == "__main__":
    unittest.main()
