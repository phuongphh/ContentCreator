from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config_drama
import storage.database as db
import storage.migrate as migrate
import storage.stories as stories
import processors.drama_rewriter as drama_rewriter
import processors.drama_writer_v3 as w3


def _draft(words=200, openings=None):
    return {
        "title": "Chuyện nhà chồng",
        "openings": openings or [
            {"type": "shock", "text": "Mẹ chồng khoá cửa nhốt tôi."},
            {"type": "question", "text": "Bạn sẽ làm gì khi bị nhốt?"},
            {"type": "confession", "text": "Tôi đã giấu cả nhà một chuyện."},
        ],
        "beats": {"opening": "a", "context": "b", "escalation": ["c", "d"],
                  "turn": "e", "ending": "f"},
        "script": " ".join(["từ"] * words),
        "question": {"text": "Bạn chọn phe nào:", "option_a": "con dâu", "option_b": "mẹ chồng"},
        "thumbnail_prompt": "ảnh", "tags": ["#drama"],
    }


GOOD = ({"opening": 8, "beats": 8, "turn": 8, "naturalness": 8, "best_opening_index": 1})
BAD = ({"opening": 8, "beats": 5, "turn": 8, "naturalness": 8, "best_opening_index": 0})


class TestNormalize(unittest.TestCase):
    def test_ac1_ac4(self):
        r = w3.normalize_draft(_draft())
        self.assertEqual(set(r["beats"]), set(w3.BEAT_KEYS))
        self.assertTrue(r["script"].endswith("con dâu hay mẹ chồng?"))
        self.assertEqual(r["vn_commentary"], "")

    def test_word_bounds(self):
        with self.assertRaises(ValueError):
            w3.normalize_draft(_draft(words=100))

    def test_ac2_distinct_and_banned(self):
        self.assertEqual(len(w3.normalize_draft(_draft())["opening_candidates"]), 3)
        bad = _draft(openings=[
            {"type": "a", "text": "Tôi có sai không?"},
            {"type": "b", "text": "x"}, {"type": "c", "text": "y"}])
        with self.assertRaises(ValueError):
            w3.normalize_draft(bad)
        same = _draft(openings=[{"type": "a", "text": "x"}, {"type": "a", "text": "y"},
                                {"type": "b", "text": "z"}])
        with self.assertRaises(ValueError):
            w3.normalize_draft(same)


class TestWriteStory(unittest.TestCase):
    story = {"id": 1, "raw_content": "Chuyện gốc\n\n---\nTOP COMMENTS FROM REDDIT:\nbình luận X",
             "metadata": {"skeleton": {"protagonist": "con dâu"}}}

    def test_ac1_prompt_uses_skeleton_and_comments(self):
        prompts = []

        def fake(prompt, model, max_tokens, label, sid):
            prompts.append(prompt)
            return _draft() if label == "drama_writer_v3" else dict(GOOD)
        with patch.object(w3, "_call_model", side_effect=fake):
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "approved")
        self.assertIn("con dâu", prompts[0])
        self.assertIn("bình luận X", prompts[0])
        self.assertEqual(res["hook"], "Bạn sẽ làm gì khi bị nhốt?")

    def test_ac3_rewrite_once_then_pass(self):
        replies = [_draft(), dict(BAD), _draft(), dict(GOOD)]
        with patch.object(w3, "_call_model", side_effect=replies) as m:
            status, _ = w3.write_story_v3(self.story)
        self.assertEqual(status, "approved")
        self.assertEqual(m.call_count, 4)

    def test_ac3_drop_after_second_failure(self):
        replies = [_draft(), dict(BAD), _draft(), dict(BAD)]
        with patch.object(w3, "_call_model", side_effect=replies), \
             patch("notifier.telegram_bot.send_alert") as alert:
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "dropped")
        self.assertIsNone(res)
        alert.assert_not_called()


class TestHook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._p = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        self._p.start()
        db.init_db()
        migrate.migrate_up()
        self.sid = stories.insert_story("reddit", "s1", "Chuyện gốc đủ dài để không bị bỏ qua nhé bạn",
                                        track="drama")
        stories.update_status(self.sid, "pending", rubric_score=6, quality_score=100)

    def tearDown(self):
        self._p.stop()

    def test_v3_on_approved_and_dropped(self):
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(w3, "write_story_v3", return_value=("approved", {"title": "t"})):
            self.assertEqual(drama_rewriter.rewrite_story(self.sid), {"title": "t"})
        self.assertEqual(stories.get_story(self.sid)["status"], "approved")
        stories.update_status(self.sid, "pending")
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(w3, "write_story_v3", return_value=("dropped", None)), \
             patch("notifier.telegram_bot.send_alert") as alert:
            self.assertIsNone(drama_rewriter.rewrite_story(self.sid))
        alert.assert_not_called()

    def test_ac5_switch_off_uses_legacy_no_critic(self):
        with patch.object(config_drama, "DRAMA_V3_ENABLED", False), \
             patch.object(w3, "write_story_v3") as v3, \
             patch.object(w3, "critique") as crit, \
             patch.object(drama_rewriter, "select_narrative", return_value=None) as legacy, \
             patch.object(drama_rewriter.anthropic, "Anthropic", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                drama_rewriter.rewrite_story(self.sid)
        legacy.assert_called()
        v3.assert_not_called()
        crit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
