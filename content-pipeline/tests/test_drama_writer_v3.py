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


def _dlg_draft(fmt="conversation"):
    d = _draft()
    d.pop("script")
    d["dialogue"] = [
        {"speaker": "AB"[i % 2], "display_name": ("An", "Bình")[i % 2],
         "gender": ("nữ", "nam")[i % 2], "text": "Câu %d. " % i + " ".join(["từ"] * 30)}
        for i in range(6)]
    return d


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
        self.assertEqual(len(w3.normalize_draft(_draft(words=290))["script"].split()) >= 290, True)
        with self.assertRaises(ValueError):
            w3.normalize_draft(_draft(words=330))

    def test_question_once_and_last(self):
        d = _draft()
        q = "Bạn chọn phe nào: con dâu hay mẹ chồng?"
        d["script"] = d["script"] + " " + q
        r = w3.normalize_draft(d)
        self.assertEqual(r["script"].count(q), 1)
        self.assertTrue(r["script"].endswith(q))

    def test_tail_kept_on_truncation(self):
        raw = "đầu " * 2000 + "CUỐI_QUAN_TRỌNG"
        body = w3._body_of({"raw_content": raw})
        self.assertIn("CUỐI_QUAN_TRỌNG", body)
        self.assertLessEqual(len(body), w3.BODY_MAX_CHARS + 10)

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

    def test_technical_failure_is_retry(self):
        with patch.object(w3, "_call_model", side_effect=RuntimeError("net")), \
             patch("notifier.telegram_bot.send_alert") as alert:
            status, res = w3.write_story_v3(self.story)
        self.assertEqual((status, res), ("retry", None))
        alert.assert_not_called()

    def test_unparsable_reply_is_retry(self):
        with patch.object(w3, "_parse_json", side_effect=ValueError("x")), \
             patch.object(w3.anthropic, "Anthropic"), \
             patch.object(w3, "log_token_usage"), \
             patch.object(w3.claude_compat, "reply_text", return_value="junk"):
            status, _ = w3.write_story_v3(self.story)
        self.assertEqual(status, "retry")

    def test_second_critic_failure_is_retry(self):
        replies = [_draft(), dict(BAD), _draft(), RuntimeError("net")]
        with patch.object(w3, "_call_model", side_effect=replies):
            status, _ = w3.write_story_v3(self.story)
        self.assertEqual(status, "retry")

    def test_ac3_drop_after_second_failure(self):
        replies = [_draft(), dict(BAD), _draft(), dict(BAD)]
        with patch.object(w3, "_call_model", side_effect=replies), \
             patch("notifier.telegram_bot.send_alert") as alert:
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "dropped")
        self.assertIsNone(res)
        alert.assert_not_called()


class TestHook(unittest.TestCase):
    story = TestWriteStory.story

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
             patch.object(drama_rewriter, "select_narrative", return_value=None), \
             patch.object(w3, "write_story_v3", return_value=("approved", {"title": "t"})):
            self.assertEqual(drama_rewriter.rewrite_story(self.sid), {"title": "t"})
        self.assertEqual(stories.get_story(self.sid)["status"], "approved")
        stories.update_status(self.sid, "pending")
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(drama_rewriter, "select_narrative", return_value=None), \
             patch.object(w3, "write_story_v3", return_value=("dropped", None)), \
             patch("notifier.telegram_bot.send_alert") as alert:
            self.assertIsNone(drama_rewriter.rewrite_story(self.sid))
        self.assertEqual(stories.get_story(self.sid)["status"], "rejected")
        alert.assert_not_called()
        stories.update_status(self.sid, "pending")
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(drama_rewriter, "select_narrative", return_value=None), \
             patch.object(w3, "write_story_v3", return_value=("retry", None)):
            self.assertIsNone(drama_rewriter.rewrite_story(self.sid))
        self.assertEqual(stories.get_story(self.sid)["status"], "pending")

    def test_dialogue_formats_v3(self):
        for fmt in ("conversation", "debate"):
            stories.update_status(self.sid, "pending", rewritten_content=None)
            replies = [_dlg_draft(fmt), dict(GOOD)]
            with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
                 patch.object(w3, "_call_model", side_effect=replies):
                st, res = w3.write_story_v3(self.story, fmt)
            self.assertEqual(st, "approved")
            self.assertEqual(res["narrative_format"], fmt)
            self.assertEqual(len(res["dialogue"]), 6)
            self.assertEqual(res["dialogue"][0]["speaker"], "A")
            self.assertEqual(set(res["beats"]), set(w3.BEAT_KEYS))
            self.assertEqual(len(res["opening_candidates"]), 3)
            self.assertTrue(res["dialogue"][-1]["text"].endswith("con dâu hay mẹ chồng?"))
            self.assertEqual(res["script"].count("con dâu hay mẹ chồng?"), 1)

    def test_dialogue_critic_rewrite_and_drop(self):
        for fmt in ("conversation", "debate"):
            with patch.object(w3, "_call_model",
                              side_effect=[_dlg_draft(), dict(BAD), _dlg_draft(), dict(GOOD)]):
                self.assertEqual(w3.write_story_v3(self.story, fmt)[0], "approved")
            with patch.object(w3, "_call_model",
                              side_effect=[_dlg_draft(), dict(BAD), _dlg_draft(), dict(BAD)]), \
                 patch("notifier.telegram_bot.send_alert") as alert:
                self.assertEqual(w3.write_story_v3(self.story, fmt), ("dropped", None))
            alert.assert_not_called()

    def test_question_in_dialogue_rewrite_once(self):
        bad = _dlg_draft()
        bad["dialogue"][2]["text"] += " BẠN CHỌN PHE NÀO con dâu, hay mẹ chồng"
        prompts = []

        def fake(prompt, model, max_tokens, label, sid):
            prompts.append(prompt)
            return [bad, _dlg_draft()][len(prompts) - 1] if label == "drama_writer_v3" \
                else dict(GOOD)
        with patch.object(w3, "_call_model", side_effect=fake):
            st, res = w3.write_story_v3(self.story, "conversation")
        self.assertEqual(st, "approved")
        self.assertIn("KHÔNG được viết câu hỏi chọn phe", prompts[1])
        self.assertEqual(res["script"].count("con dâu hay mẹ chồng?"), 1)
        self.assertTrue(res["dialogue"][-1]["text"].endswith("con dâu hay mẹ chồng?"))

    def test_question_in_dialogue_twice_is_retry(self):
        bad = _dlg_draft()
        bad["dialogue"][2]["text"] += " Bạn chọn phe nào con dâu hay mẹ chồng"
        with patch.object(w3, "_call_model", side_effect=[bad, bad, bad, bad]), \
             patch("notifier.telegram_bot.send_alert") as alert:
            st, res = w3.write_story_v3(self.story, "debate")
        self.assertEqual((st, res), ("retry", None))
        alert.assert_not_called()

    def test_prompts_forbid_question_in_dialogue(self):
        for fmt in ("conversation", "debate"):
            p = w3.build_prompt(self.story, "", fmt)
            self.assertIn("KHÔNG viết câu hỏi chọn phe trong dialogue", p)

    def test_dialogue_saved_in_stock(self):
        for fmt in ("conversation", "debate"):
            stories.update_status(self.sid, "pending", rewritten_content=None)
            with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
                 patch.object(w3, "_call_model",
                              side_effect=[_dlg_draft(), dict(GOOD)]), \
                 patch.object(drama_rewriter, "select_narrative",
                              return_value={"sequence": 5, "format": fmt}), \
                 patch.object(drama_rewriter, "save_narrative") as save:
                out = drama_rewriter.rewrite_story(self.sid)
            self.assertEqual(out["narrative_format"], fmt)
            self.assertEqual(save.call_args[0][1], "approved")
            self.assertEqual(save.call_args[0][3]["sequence"], 5)

    def test_switch_off_dialogue_uses_legacy(self):
        for fmt in ("conversation", "debate"):
            with patch.object(config_drama, "DRAMA_V3_ENABLED", False), \
                 patch.object(drama_rewriter, "select_narrative",
                              return_value={"sequence": 5, "format": fmt}), \
                 patch.object(w3, "write_story_v3") as v3, \
                 patch.object(w3, "critique") as crit, \
                 patch.object(drama_rewriter.anthropic, "Anthropic",
                              side_effect=RuntimeError("legacy")):
                with self.assertRaises(RuntimeError):
                    drama_rewriter.rewrite_story(self.sid)
            v3.assert_not_called()
            crit.assert_not_called()

    def test_narrative_v3_keeps_format(self):
        res = {"title": "t"}
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(drama_rewriter, "select_narrative",
                          return_value={"sequence": 1, "format": "narrative"}), \
             patch.object(drama_rewriter, "save_narrative") as save, \
             patch.object(w3, "write_story_v3", return_value=("approved", res)):
            out = drama_rewriter.rewrite_story(self.sid)
        self.assertEqual(out["narrative_format"], "narrative")
        save.assert_called_once()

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
