"""parked status is not usable stock (Story 2, AC1)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import storage.database as db
import storage.migrate as migrate
import storage.stories as stories


class TestParkedNotCounted(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patch = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        self._patch.start()
        db.init_db()
        migrate.migrate_up()

    def tearDown(self):
        self._patch.stop()

    def test_parked_excluded(self):
        a = stories.insert_story("reddit", "pk1", "a" * 50)
        stories.update_status(a, "parked", rubric_score=6)
        b = stories.insert_story("reddit", "pk2", "b" * 50)
        stories.update_status(b, "parked", rewritten_content="{}")
        self.assertEqual(stories.count_producible("drama"), 0)
        self.assertEqual(stories.count_scored_unused("drama"), 0)
        self.assertEqual(sum(stories.count_approved_unused_by_format("drama").values()), 0)
        self.assertEqual(stories.get_pending(track="drama"), [])


if __name__ == "__main__":
    unittest.main()
