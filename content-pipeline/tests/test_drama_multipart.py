"""Part A — multi-part scripts (mocked model, no network)."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config_drama
import processors.drama_rewriter as drama_rewriter
import processors.drama_writer_v3 as w3

QUESTION = "Theo bạn, cô con dâu đúng hay mẹ chồng đúng?"
CLIFF = "Và rồi cánh cửa phòng bật mở, người đứng đó là"
RECAP = "Ở phần trước, Lan phát hiện chồng giấu tiền."


def _beats():
    return {"opening": "a", "context": "b", "escalation": ["c", "d"], "turn": "e", "ending": "f"}


def _openings():
    return [{"type": "shock", "text": "Tôi không ngờ chồng mình lại làm vậy."},
            {"type": "hỏi", "text": "Bạn sẽ làm gì khi thấy tin nhắn đó?"},
            {"type": "thú nhận", "text": "Tôi đã im lặng suốt ba năm."}]


def _body(words):
    return " ".join(["chữ"] * words) + "."


def _part(i, total, words=150):
    p = {"part": i, "beats": _beats(), "script": _body(words)}
    if i == 1:
        p["openings"] = _openings()
    else:
        p["recap"] = RECAP
    if i < total:
        p["cliffhanger"] = CLIFF
    else:
        p["question"] = {"text": QUESTION}
    return p


def _draft(total, count=None, words=150):
    count = total if count is None else count
    return {"title": "Chuyện nhà chồng", "thumbnail_prompt": "t", "tags": ["drama"],
            "parts": [_part(i, count, words) for i in range(1, count + 1)]}


CRITIC = {"opening": 8, "beats": 8, "turn": 8, "naturalness": 8,
          "best_opening_index": 0, "fixes": []}


def _story(score=85, parts=2):
    return {"id": 7, "quality_score": score, "raw_content": "truyện gốc",
            "metadata": {"scoring": {"parts": parts, "skeleton": {}}}}


class MultipartBase(unittest.TestCase):
    def setUp(self):
        for name, value in (("DRAMA_MULTIPART_ENABLED", True),
                            ("DRAMA_MULTIPART_MIN_SCORE", 80.0),
                            ("DRAMA_V3_DROP_THRESHOLD", 0.0)):
            p = patch.object(config_drama, name, value)
            p.start()
            self.addCleanup(p.stop)

    def _write(self, draft, story=None, total=2):
        calls = []

        def fake(prompt, model, max_tokens, label, story_id):
            calls.append(label)
            return CRITIC if label == "drama_critic_v3" else draft

        with patch.object(w3, "_call_model", side_effect=fake):
            return w3.write_story_multipart(story or _story(parts=total), total), calls


class TestEligibility(MultipartBase):
    def test_score_85_and_two_parts_is_multipart(self):
        self.assertEqual(w3.multipart_count(_story(85, 2)), 2)
        self.assertEqual(w3.multipart_count(_story(80, 3)), 3)

    def test_score_75_is_single_part(self):
        self.assertEqual(w3.multipart_count(_story(75, 2)), 1)

    def test_one_part_suggestion_or_missing_score_is_single(self):
        self.assertEqual(w3.multipart_count(_story(90, 1)), 1)
        self.assertEqual(w3.multipart_count(_story(None, 2)), 1)

    def test_threshold_is_configurable(self):
        with patch.object(config_drama, "DRAMA_MULTIPART_MIN_SCORE", 70.0):
            self.assertEqual(w3.multipart_count(_story(75, 2)), 2)

    def test_switch_off_is_always_single(self):
        with patch.object(config_drama, "DRAMA_MULTIPART_ENABLED", False):
            self.assertEqual(w3.multipart_count(_story(95, 3)), 1)


class TestWriteMultipart(MultipartBase):
    def test_two_valid_parts(self):
        (status, result), calls = self._write(_draft(2))
        self.assertEqual(status, "approved")
        self.assertEqual(len(result["parts"]), 2)
        self.assertEqual(result["total_parts"], 2)
        self.assertEqual(result["narrative_format"], "narrative")
        first, second = result["parts"]
        self.assertEqual(first["cliffhanger"], CLIFF)
        self.assertTrue(first["script"].endswith(CLIFF))
        self.assertNotIn("question", first)
        self.assertEqual(second["question"]["text"], QUESTION)
        self.assertTrue(second["script"].startswith(RECAP))
        self.assertTrue(second["script"].endswith(QUESTION))
        self.assertNotIn("cliffhanger", second)
        # Top-level fields describe part 1 (a renderer without multipart support).
        self.assertEqual(result["script"], first["script"])
        # The critic ran on each part.
        self.assertEqual(calls.count("drama_critic_v3"), 2 * calls.count("drama_writer_v3_multipart"))

    def test_clip_queries_are_requested_and_kept_per_part(self):
        draft = _draft(2)
        draft["parts"][0]["bg_queries"] = {"opening": "rainy window", "turn": "woman face"}
        draft["parts"][1]["bg_queries"] = {"opening": "hospital corridor"}
        (status, result), _ = self._write(draft)
        self.assertEqual(status, "approved")
        self.assertEqual(result["parts"][0]["bg_queries"], {"opening": "rainy window"})
        self.assertEqual(result["parts"][1]["bg_queries"], {"opening": "hospital corridor"})
        self.assertEqual(result["bg_queries"], {"opening": "rainy window"})
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", True):
            self.assertIn("bg_queries", w3.build_multipart_prompt(_story(), 2))
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", False):
            self.assertNotIn("bg_queries", w3.build_multipart_prompt(_story(), 2))

    def test_critic_prompt_carries_part_aware_rules(self):
        prompts = []

        def fake(prompt, model, max_tokens, label, story_id):
            if label == "drama_critic_v3":
                prompts.append(prompt)
                return CRITIC
            return _draft(2)

        with patch.object(w3, "_call_model", side_effect=fake):
            w3.write_story_multipart(_story(parts=2), 2)
        self.assertIn("PHẦN 1/2", prompts[0])
        self.assertIn("KHÔNG có câu hỏi", prompts[0])
        self.assertIn("PHẦN 2/2", prompts[1])
        self.assertIn("Phần cuối PHẢI có câu hỏi", prompts[1])

    def test_three_suggested_two_returned_is_failure(self):
        (status, result), _ = self._write(_draft(3, count=2), total=3)
        self.assertEqual(status, "needs_review")
        self.assertNotIn("parts", result)

    def test_part_too_long_fails_whole_story(self):
        draft = _draft(2)
        draft["parts"][1]["script"] = _body(400)
        (status, result), _ = self._write(draft)
        self.assertEqual(status, "needs_review")
        self.assertNotIn("parts", result)

    def test_cliffhanger_over_20_words_fails(self):
        draft = _draft(2)
        draft["parts"][0]["cliffhanger"] = " ".join(["từ"] * 21)
        (status, _), _ = self._write(draft)
        self.assertEqual(status, "needs_review")

    def test_question_in_non_final_part_fails(self):
        draft = _draft(2)
        draft["parts"][0]["question"] = {"text": QUESTION}
        (status, _), _ = self._write(draft)
        self.assertEqual(status, "needs_review")

    def test_recap_must_be_one_sentence(self):
        draft = _draft(2)
        draft["parts"][1]["recap"] = "Câu một. Câu hai."
        (status, _), _ = self._write(draft)
        self.assertEqual(status, "needs_review")


class TestRewriterRouting(MultipartBase):
    def _run(self, story, v3_enabled=True):
        saved = {}

        def fake_update(story_id, status, **fields):
            saved["status"] = status
            saved.update(fields)

        with patch.object(config_drama, "DRAMA_V3_ENABLED", v3_enabled), \
             patch.object(config_drama, "DRAMA_CATEGORY_PLAN_ENABLED", False), \
             patch.object(drama_rewriter, "get_story", return_value=story), \
             patch.object(drama_rewriter, "select_narrative",
                          return_value={"sequence": 1, "format": "debate"}), \
             patch.object(drama_rewriter, "update_status", side_effect=fake_update), \
             patch.object(drama_rewriter, "save_narrative") as save, \
             patch.object(w3, "_call_model",
                          side_effect=lambda p, m, t, label, s: CRITIC
                          if label == "drama_critic_v3" else _draft(2)):
            result = drama_rewriter._rewrite_story(story["id"])
        return result, saved, save

    def test_multipart_story_is_stored_whole_and_skips_rotation(self):
        result, saved, save = self._run(_story(85, 2))
        self.assertEqual(saved["status"], "approved")
        stored = json.loads(saved["rewritten_content"])
        self.assertEqual(len(stored["parts"]), 2)
        self.assertEqual(stored["narrative_format"], "narrative")
        save.assert_not_called()

    def test_low_score_story_uses_single_part_path(self):
        with patch.object(w3, "write_story_v3", return_value=("approved", {"v3": True})) as one, \
             patch.object(w3, "write_story_multipart") as multi:
            story = _story(75, 2)
            with patch.object(drama_rewriter, "get_story", return_value=story), \
                 patch.object(drama_rewriter, "select_narrative", return_value=None), \
                 patch.object(drama_rewriter, "update_status"), \
                 patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
                 patch.object(config_drama, "DRAMA_CATEGORY_PLAN_ENABLED", False):
                drama_rewriter._rewrite_story(7)
        one.assert_called_once()
        multi.assert_not_called()

    def test_failed_multipart_saves_no_parts(self):
        story = _story(85, 3)
        saved = {}
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch.object(config_drama, "DRAMA_CATEGORY_PLAN_ENABLED", False), \
             patch.object(drama_rewriter, "get_story", return_value=story), \
             patch.object(drama_rewriter, "select_narrative", return_value=None), \
             patch.object(drama_rewriter, "update_status",
                          side_effect=lambda sid, status, **f: saved.update(status=status, **f)), \
             patch.object(w3, "_call_model",
                          side_effect=lambda p, m, t, label, s: CRITIC
                          if label == "drama_critic_v3" else _draft(3, count=2)):
            self.assertIsNone(drama_rewriter._rewrite_story(7))
        self.assertEqual(saved["status"], "needs_review")
        self.assertNotIn("parts", json.loads(saved["rewritten_content"]))


if __name__ == "__main__":
    unittest.main()
