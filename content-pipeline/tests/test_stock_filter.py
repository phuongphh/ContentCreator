"""Tests for storage/stock_filter.py (Story 2)."""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import storage.database as db
import storage.migrate as migrate
import storage.stories as stories
import storage.stock_filter as sf
import processors.drama_scorer as drama_scorer


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patch = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        self._patch.start()
        db.init_db()
        migrate.migrate_up()

    def tearDown(self):
        self._patch.stop()

    def _add(self, sid, source="huggingface", status="pending", score=None, raw=None, meta=None):
        i = stories.insert_story(source, sid, raw or ("unique body text for " + sid) * 3,
                                 track="drama", metadata=meta)
        conn = db.get_connection()
        conn.execute("UPDATE stories SET status=?, source_score=?, rubric_score=5, "
                     "rewritten_content='x' WHERE id=?", (status, score, i))
        conn.commit()
        conn.close()
        return i


class TestBackfill(Base):
    def _csv(self):
        path = os.path.join(self.tmp, "a.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["id", "title", "text", "verdict", "comment1", "comment2", "score"])
            w.writerow(["abc123", "t", "b", "NTA", "c1 " + "x" * 60, "c2 " + "y" * 60, "2500"])
            w.writerow(["prod99", "t", "b", "YTA", "c1 " + "x" * 60, "", "1800"])
        return path

    def test_backfill(self):
        pend = self._add("aita_csv_abc123")
        prod = self._add("hf_ds_prod99", status="produced")
        before = {i: stories.get_story(i) for i in (pend, prod)}
        path = self._csv()
        sf.backfill(path, apply=False)
        self.assertIsNone(stories.get_story(pend)["source_score"])
        sf.backfill(path, apply=True)
        p = stories.get_story(pend)
        self.assertEqual(p["source_score"], 2500)
        self.assertEqual(p["metadata"]["verdict"], "nta")
        self.assertEqual(len(p["metadata"]["top_comments"]), 2)
        self.assertIn("TOP COMMENTS FROM REDDIT", p["raw_content"])
        self.assertEqual(p["content_hash"], before[pend]["content_hash"])
        q = stories.get_story(prod)
        self.assertEqual(q["source_score"], 1800)
        self.assertEqual(q["raw_content"], before[prod]["raw_content"])
        self.assertEqual(q["metadata"]["verdict"], "yta")


class TestPark(Base):
    def test_park_six_rows(self):
        low = self._add("r_low", status="approved", score=50)
        high = self._add("r_high", status="approved", score=5000,
                         meta={"drama_youtube_narrative": "debate", "k": 1})
        nos = self._add("r_gs", source="gsheet")
        vn = self._add("r_vn", source="vn_original")
        prod = self._add("r_prod", status="produced", score=10)
        vid = self._add("r_vid", status="approved", score=9000)
        with patch.object(sf, "get_videos_by_story",
                          side_effect=lambda sid: [{"status": "draft"}] if sid == vid else []):
            sf.park(apply=False)
            self.assertEqual(stories.get_story(low)["status"], "approved")
            sf.park(apply=True)
        g = stories.get_story
        self.assertEqual(g(low)["status"], "parked")
        self.assertEqual(g(low)["rubric_score"], 5)
        h = g(high)
        self.assertEqual(h["status"], "pending")
        self.assertIsNone(h["rubric_score"])
        self.assertIsNone(h["rewritten_content"])
        self.assertNotIn("drama_youtube_narrative", h["metadata"])
        self.assertEqual(h["metadata"]["k"], 1)
        self.assertEqual(g(nos)["status"], "parked")
        self.assertEqual(g(vn)["status"], "pending")
        self.assertEqual(g(prod)["status"], "produced")
        self.assertEqual(g(vid)["status"], "approved")


class TestParkLegacyReddit(Base):
    def test_park_reads_metadata_upvotes(self):
        """Finding Codex PR #193: story Reddit cũ (source_score NULL, upvote nằm
        trong metadata.upvotes) phải được xét theo upvote thật, không bị park oan."""
        high = self._add("rd_high", source="reddit", status="approved",
                         meta={"upvotes": 5000, "subreddit": "ProRevenge"})
        low = self._add("rd_low2", source="reddit", status="approved",
                        meta={"upvotes": 300})
        sf.park(apply=True)
        self.assertEqual(stories.get_story(high)["status"], "pending")
        self.assertIsNone(stories.get_story(high)["rewritten_content"])
        self.assertEqual(stories.get_story(low)["status"], "parked")

    def test_effective_source_score(self):
        f = stories.effective_source_score
        self.assertEqual(f({"source_score": 1200, "metadata": {"upvotes": 5}}), 1200)
        self.assertEqual(f({"source_score": None, "metadata": {"upvotes": "3400"}}), 3400)
        self.assertEqual(f({"source_score": None, "metadata": '{"upvotes": 77}'}), 77)
        self.assertIsNone(f({"source_score": None, "metadata": {"score": 50}}))
        self.assertIsNone(f({"source_score": None, "metadata": "not json"}))


class TestScorerGuard(Base):
    def test_guard_parks_without_haiku(self):
        sid = self._add("gs1", source="gsheet")
        conn = db.get_connection()
        conn.execute("UPDATE stories SET rubric_score=NULL WHERE id=?", (sid,))
        conn.commit()
        conn.close()
        with patch.object(drama_scorer.anthropic, "Anthropic") as client:
            n = drama_scorer.score_all_pending()
        client.assert_not_called()
        self.assertEqual(n, 0)
        self.assertEqual(stories.get_story(sid)["status"], "parked")

    def test_guard_uses_legacy_reddit_upvotes(self):
        """Story Reddit cũ chỉ có metadata.upvotes: dưới ngưỡng thì park, không
        gọi Haiku — không còn miễn trừ cứng cho nguồn 'reddit'."""
        low = self._add("rd_low", source="reddit", meta={"upvotes": 200})
        conn = db.get_connection()
        conn.execute("UPDATE stories SET rubric_score=NULL WHERE id=?", (low,))
        conn.commit()
        conn.close()
        with patch.object(drama_scorer.anthropic, "Anthropic") as client:
            drama_scorer.score_all_pending()
        client.assert_not_called()
        self.assertEqual(stories.get_story(low)["status"], "parked")

    def test_exempt_default(self):
        self.assertEqual(drama_scorer.config.DRAMA_SCORE_EXEMPT_SOURCES,
                         ["vn_original", "url_seed"])


if __name__ == "__main__":
    unittest.main()
