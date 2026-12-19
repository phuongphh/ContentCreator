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
        "question": {"text": "Bạn chọn phe con dâu hay mẹ chồng?"},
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


GOOD = ({"opening": 8, "beats": 8, "turn": 8, "naturalness": 8, "best_opening_index": 1,
         "fixes": []})
BAD = ({"opening": 8, "beats": 5, "turn": 8, "naturalness": 8, "best_opening_index": 0,
        "fixes": ["sửa A", "sửa B", "sửa C"]})


class TestNormalize(unittest.TestCase):
    def test_ac1_ac4(self):
        r = w3.normalize_draft(_draft())
        self.assertEqual(set(r["beats"]), set(w3.BEAT_KEYS))
        self.assertTrue(r["script"].endswith("con dâu hay mẹ chồng?"))
        self.assertEqual(r["vn_commentary"], "")
        self.assertEqual(r["question"]["text"], "Bạn chọn phe con dâu hay mẹ chồng?")

    def test_ac2_question_too_long_or_no_mark(self):
        d = _draft()
        d["question"] = {"text": " ".join(["từ"] * 20) + " hay không?"}
        with self.assertRaises(ValueError):
            w3.normalize_draft(d)
        d = _draft()
        d["question"] = {"text": "Bạn chọn con dâu hay mẹ chồng"}
        with self.assertRaises(ValueError):
            w3.normalize_draft(d)

    def test_ac3_model_closing_question_removed(self):
        d = _draft()
        d["script"] = d["script"] + ". Các bạn nghĩ sao về chuyện này?"
        r = w3.normalize_draft(d)
        self.assertEqual(r["script"].count("?"), 1)
        self.assertNotIn("nghĩ sao", r["script"])
        self.assertTrue(r["script"].endswith("con dâu hay mẹ chồng?"))

    def test_ac4_filter_fixes(self):
        self.assertFalse(hasattr(w3, "filter_fixes"))
        base = os.path.join(os.path.dirname(__file__), "..", "prompts", "drama")
        t = open(os.path.join(base, "critic_v3.v3.txt"), encoding="utf-8").read()
        self.assertIn("QUY TẮC CỐ ĐỊNH", t)
        self.assertIn("KHÔNG đưa chỉ dẫn mâu thuẫn", t)

    def test_ac5_rewrite_rejection_logged(self):
        story = {"id": 77, "raw_content": "x", "metadata": {}}
        bad = _draft(words=50)
        with patch.object(w3, "_call_model", side_effect=[_draft(), dict(BAD), bad]), \
             self.assertLogs(w3.logger, level="WARNING") as cm:
            w3.write_story_v3(story)
        self.assertTrue(any("rewrite rejected" in m and "77" in m for m in cm.output))

    def test_ac6_new_prompts_exist(self):
        base = os.path.join(os.path.dirname(__file__), "..", "prompts", "drama")
        for n in ("writer_v3.v4", "writer_v3_conversation.v4", "writer_v3_debate.v4",
                  "critic_v3.v3"):
            self.assertTrue(os.path.exists(os.path.join(base, n + ".txt")))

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
        d["question"] = {"text": q}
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

    def test_ac1_fixes_verbatim_and_truncated(self):
        prompts = []
        bad = dict(BAD)
        bad["fixes"] = ["một", "hai", "ba", "bốn", "năm"]
        replies = [_draft(), bad, _draft(), dict(GOOD)]

        def fake(prompt, model, max_tokens, label, sid):
            prompts.append(prompt)
            return replies[len(prompts) - 1]
        with patch.object(w3, "_call_model", side_effect=fake):
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "approved")
        for note in ("một", "hai", "ba"):
            self.assertIn(note, prompts[2])
        self.assertNotIn("bốn", prompts[2])
        self.assertEqual(len(prompts), 4)

    def test_rewrite_prompt_has_first_draft_and_notes(self):
        prompts = []
        replies = [_draft(), dict(BAD), _draft(), dict(GOOD)]

        def fake(prompt, model, max_tokens, label, sid):
            prompts.append(prompt)
            return replies[len(prompts) - 1]
        with patch.object(w3, "_call_model", side_effect=fake):
            w3.write_story_v3(self.story)
        p = prompts[2]
        self.assertIn("từ từ từ", p)
        for o in ("Mẹ chồng khoá cửa nhốt tôi.", "Bạn sẽ làm gì khi bị nhốt?",
                  "Tôi đã giấu cả nhà một chuyện."):
            self.assertIn(o, p)
        for n in ("sửa A", "sửa B", "sửa C"):
            self.assertIn(n, p)
        self.assertIn("GIỮ NGUYÊN", p)
        self.assertNotIn("BẢN NHÁP ĐẦU TIÊN", prompts[0])

    def test_bad_critic_scores_are_retry(self):
        for key, val in (("beats", None), ("beats", 0), ("beats", 11), ("beats", "abc")):
            bad = dict(GOOD)
            if val is None:
                del bad[key]
            else:
                bad[key] = val
            with patch.object(w3, "_call_model", side_effect=[_draft(), bad, _draft(), bad]):
                # Valid scripts that the critic could not score: not a script problem.
                self.assertEqual(w3.write_story_v3(self.story), ("retry", None))

    def test_v3_prompts_exist_v2_untouched(self):
        base = os.path.join(os.path.dirname(__file__), "..", "prompts", "drama")
        for n in ("writer_v3", "writer_v3_conversation", "writer_v3_debate"):
            self.assertTrue(os.path.exists(os.path.join(base, n + ".v3.txt")))
            v2 = open(os.path.join(base, n + ".v2.txt"), encoding="utf-8").read()
            self.assertNotIn("FIRST_DRAFT", v2)

    def test_ac2_low_scores_approved_and_stored(self):
        low = {"opening": 3, "beats": 3, "turn": 3, "naturalness": 3, "best_opening_index": 0,
               "fixes": ["x", "y"]}
        with patch.object(w3, "_call_model", side_effect=[_draft(), low, _draft(), dict(low)]):
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "approved")
        self.assertEqual(set(res["critic_scores"]), set(w3.SCORE_KEYS))
        self.assertEqual(res["critic_fixes"], ["x", "y"])

    def test_ac3_keeps_higher_average(self):
        first = {"opening": 5, "beats": 5, "turn": 5, "naturalness": 5, "best_opening_index": 0,
                 "fixes": ["f"]}
        second = {"opening": 8, "beats": 7, "turn": 8, "naturalness": 7, "best_opening_index": 0,
                  "fixes": []}
        d1, d2 = _draft(), _draft()
        d1["title"], d2["title"] = "Bản 1", "Bản 2"
        with patch.object(w3, "_call_model", side_effect=[d1, first, d2, second]):
            self.assertEqual(w3.write_story_v3(self.story)[1]["title"], "Bản 2")
        d1, d2 = _draft(), _draft()
        d1["title"], d2["title"] = "Bản 1", "Bản 2"
        with patch.object(w3, "_call_model", side_effect=[d1, second, d2, first]):
            self.assertEqual(w3.write_story_v3(self.story)[1]["title"], "Bản 1")

    def test_ac4_drop_threshold(self):
        low = {"opening": 3, "beats": 3, "turn": 3, "naturalness": 3, "best_opening_index": 0,
               "fixes": []}
        self.assertEqual(config_drama.DRAMA_V3_DROP_THRESHOLD, 0)
        with patch.object(config_drama, "DRAMA_V3_DROP_THRESHOLD", 5.0), \
             patch.object(w3, "_call_model", side_effect=[_draft(), low, _draft(), dict(low)]):
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "needs_review")
        self.assertIsNotNone(res)

    def test_ac5_v2_prompts_exist_v1_kept(self):
        base = os.path.join(os.path.dirname(__file__), "..", "prompts", "drama")
        for n in ("critic_v3", "writer_v3", "writer_v3_conversation", "writer_v3_debate"):
            self.assertTrue(os.path.exists(os.path.join(base, n + ".v2.txt")))
            self.assertTrue(os.path.exists(os.path.join(base, n + ".v1.txt")))
        self.assertNotIn("fixes", open(os.path.join(base, "critic_v3.v1.txt"),
                                       encoding="utf-8").read())
        self.assertIn("fixes", open(os.path.join(base, "critic_v3.v2.txt"),
                                    encoding="utf-8").read())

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
        self.assertEqual(status, "needs_review")

    def test_api_error_is_retry(self):
        with patch.object(w3, "_call_model", side_effect=ConnectionError("net")):
            self.assertEqual(w3.write_story_v3(self.story), ("retry", None))

    def test_non_script_reply_needs_review_with_raw(self):
        def fake(prompt, model, max_tokens, label, sid):
            w3._LAST_REPLY[0] = "I refuse"
            raise ValueError("no JSON object in reply")
        with patch.object(w3, "_call_model", side_effect=fake):
            st, res = w3.write_story_v3(self.story)
        self.assertEqual(st, "needs_review")
        self.assertEqual(res["_raw_reply"], "I refuse")
        self.assertIn("no JSON", res["_rewrite_error"])

    def test_fix_with_old_keywords_reaches_rewrite(self):
        prompts = []
        bad = dict(BAD)
        bad["fixes"] = ["Thêm câu mở thứ 4"]
        replies = [_draft(), bad, _draft(), dict(GOOD)]

        def fake(prompt, model, max_tokens, label, sid):
            prompts.append(prompt)
            return replies[len(prompts) - 1]
        with patch.object(w3, "_call_model", side_effect=fake):
            w3.write_story_v3(self.story)
        self.assertIn("Thêm câu mở thứ 4", prompts[2])

    def test_dialogue_first_draft_without_question(self):
        q = "Bạn chọn phe con dâu hay mẹ chồng?"
        res = w3.normalize_draft(_dlg_draft(), "conversation")
        self.assertNotIn(q, res["dialogue"][-1]["text"])
        self.assertTrue(res["script"].endswith(q))
        block = w3._first_draft_block(res)
        payload = json.loads(block.split("(toàn bộ):\n", 1)[1].split("\nHãy SỬA", 1)[0])
        self.assertFalse(payload["body"][-1]["text"].endswith(q))
        self.assertNotIn(q, json.dumps(payload["body"], ensure_ascii=False))

    def test_valid_draft_with_critic_outage_is_retry(self):
        """Invalid script first, then a valid script whose critic call fails: stay pending."""
        replies = [ValueError("no JSON object in reply"), _draft(), ConnectionError("net")]

        def fake(prompt, model, max_tokens, label, sid):
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with patch.object(w3, "_call_model", side_effect=fake):
            self.assertEqual(w3.write_story_v3(self.story), ("retry", None))

    def test_invalid_script_then_api_error_is_retry(self):
        replies = [ValueError("no JSON object in reply"), ConnectionError("net")]

        def fake(prompt, model, max_tokens, label, sid):
            raise replies.pop(0)
        with patch.object(w3, "_call_model", side_effect=fake):
            self.assertEqual(w3.write_story_v3(self.story), ("retry", None))

    def test_second_critic_failure_keeps_first_draft(self):
        replies = [_draft(), dict(BAD), _draft(), RuntimeError("net")]
        with patch.object(w3, "_call_model", side_effect=replies):
            status, res = w3.write_story_v3(self.story)
        self.assertEqual(status, "approved")
        self.assertIsNotNone(res)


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

    def test_v3_on_approved_and_needs_review(self):
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(drama_rewriter, "select_narrative", return_value=None), \
             patch.object(w3, "write_story_v3", return_value=("approved", {"title": "t"})):
            self.assertEqual(drama_rewriter.rewrite_story(self.sid), {"title": "t"})
        self.assertEqual(stories.get_story(self.sid)["status"], "approved")
        stories.update_status(self.sid, "pending")
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(drama_rewriter, "select_narrative", return_value=None), \
             patch.object(w3, "write_story_v3", return_value=("needs_review", {"title": "t"})), \
             patch("notifier.telegram_bot.send_alert") as alert:
            self.assertIsNone(drama_rewriter.rewrite_story(self.sid))
        self.assertEqual(stories.get_story(self.sid)["status"], "needs_review")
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
            self.assertFalse(any("con dâu hay mẹ chồng?" in t["text"] for t in res["dialogue"]))
            self.assertTrue(res["script"].endswith("con dâu hay mẹ chồng?"))
            self.assertEqual(res["script"].count("con dâu hay mẹ chồng?"), 1)

    def test_dialogue_critic_rewrite_and_drop(self):
        for fmt in ("conversation", "debate"):
            with patch.object(w3, "_call_model",
                              side_effect=[_dlg_draft(), dict(BAD), _dlg_draft(), dict(GOOD)]):
                self.assertEqual(w3.write_story_v3(self.story, fmt)[0], "approved")
            with patch.object(w3, "_call_model",
                              side_effect=[_dlg_draft(), dict(BAD), _dlg_draft(), dict(BAD)]), \
                 patch("notifier.telegram_bot.send_alert") as alert:
                self.assertEqual(w3.write_story_v3(self.story, fmt)[0], "approved")
            alert.assert_not_called()

    def test_question_in_dialogue_rewrite_once(self):
        bad = _dlg_draft()
        bad["dialogue"][2]["text"] += " Bạn chọn phe con dâu hay mẹ chồng?"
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
        self.assertFalse(any("con dâu hay mẹ chồng?" in t["text"] for t in res["dialogue"]))

    def test_question_in_dialogue_twice_is_retry(self):
        bad = _dlg_draft()
        bad["dialogue"][2]["text"] += " Bạn chọn phe con dâu hay mẹ chồng?"
        with patch.object(w3, "_call_model", side_effect=[bad, bad, bad, bad]), \
             patch("notifier.telegram_bot.send_alert") as alert:
            st, res = w3.write_story_v3(self.story, "debate")
        self.assertEqual(st, "needs_review")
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
