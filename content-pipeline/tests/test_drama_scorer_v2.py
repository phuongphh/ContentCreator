"""Scorer v2 (Story 4): thang 100, xương truyện, xếp hạng.

Viết bằng unittest vì CI chạy `python -m unittest` (không cài pytest).
"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import storage.database as db
import storage.migrate as migrate
import storage.stories as stories
from processors import drama_scorer
from processors.drama_scorer import _trim_middle, _validate_v2

_KEYS = ("hook", "stakes", "escalation", "twist", "payoff", "emotion", "comment_bait")


def _resp(scores, safe=1, loc=1, category="gia_dinh"):
    return {
        "scores": dict(zip(_KEYS, scores)), "safe": safe, "localizable": loc,
        "category": category, "format_hint": "narrative", "parts": 1,
        "skeleton": {"beats": ["a", "b", "c"], "protagonist": "con dâu",
                     "twist": "lật"},
        "reason": "r",
    }


def _message(payload):
    block = MagicMock()
    block.type = "text"
    block.text = payload if isinstance(payload, str) else json.dumps(payload)
    message = MagicMock()
    message.content = [block]
    return message


def _mock_anthropic(*payloads):
    """Mỗi lần gọi model trả lần lượt một payload."""
    client = MagicMock()
    client.messages.create.side_effect = [_message(p) for p in payloads]
    return patch.object(drama_scorer.anthropic, "Anthropic", return_value=client), client


class TestValidateV2(unittest.TestCase):
    def test_quality_computed_server_side(self):
        r = _validate_v2(_resp([8, 8, 7, 7, 8, 8, 7]))
        self.assertEqual(r["quality_score"], 76)
        self.assertEqual(_validate_v2(_resp([5, 5, 5, 5, 3, 5, 5]))["quality_score"], 47)

    def test_missing_or_out_of_range_raises(self):
        bad = _resp([8, 8, 7, 7, 8, 8, 7])
        del bad["scores"]["payoff"]
        with self.assertRaises(ValueError):
            _validate_v2(bad)
        with self.assertRaises(ValueError):
            _validate_v2(_resp([11, 8, 7, 7, 8, 8, 7]))

    def test_unknown_category_falls_back(self):
        r = _validate_v2(_resp([8, 8, 7, 7, 8, 8, 7], category="zzz"))
        self.assertEqual(r["category"], "khac")


class TestTrimMiddle(unittest.TestCase):
    def test_keeps_head_and_tail(self):
        text = "H" * 15000 + "M" * 10000 + "T" * 5000
        out = _trim_middle(text, 12000)
        self.assertTrue(out.startswith("H" * 8000))
        self.assertIn("\n[...]\n", out)
        self.assertTrue(out.endswith("T" * 4000))
        self.assertNotIn("M", out)
        self.assertEqual(_trim_middle("short", 12000), "short")


class V2Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        p.start()
        self.addCleanup(p.stop)
        v = patch.object(db.config, "DRAMA_SCORER_PROMPT_VERSION", "v2")
        v.start()
        self.addCleanup(v.stop)
        db.init_db()
        migrate.migrate_up()

    def _story(self, sid="s1", raw="Some drama story content here.", **kw):
        kw.setdefault("source_score", 5000)
        return stories.insert_story("reddit", sid, raw, track="drama", **kw)


class TestScoreStoryV2(V2Base):
    def test_passing_story(self):
        sid = self._story(metadata={"url": "keep-me"})
        ctx, _ = _mock_anthropic(_resp([8, 8, 7, 7, 8, 8, 7]))
        with ctx:
            drama_scorer.score_story(sid)
        s = stories.get_story(sid)
        self.assertEqual(s["status"], "pending")
        self.assertEqual(s["quality_score"], 76)
        self.assertEqual(s["rubric_score"], 5)
        self.assertEqual(s["category"], "gia_dinh")
        self.assertEqual(s["metadata"]["url"], "keep-me")  # không mất khoá khác
        scoring = s["metadata"]["scoring"]
        self.assertEqual(scoring["version"], "v2")
        self.assertEqual(scoring["skeleton"]["beats"], ["a", "b", "c"])

    def test_low_quality_rejected(self):
        sid = self._story()
        ctx, _ = _mock_anthropic(_resp([5, 5, 5, 5, 3, 5, 5]))
        with ctx:
            drama_scorer.score_story(sid)
        s = stories.get_story(sid)
        self.assertEqual(s["status"], "rejected")
        self.assertEqual(s["quality_score"], 47)

    def test_unsafe_rejected_even_with_high_scores(self):
        sid = self._story()
        ctx, _ = _mock_anthropic(_resp([9, 9, 9, 9, 9, 9, 9], safe=0))
        with ctx:
            drama_scorer.score_story(sid)
        self.assertEqual(stories.get_story(sid)["status"], "rejected")

    def test_invalid_reply_is_retried(self):
        sid = self._story()
        bad = _resp([8, 8, 7, 7, 8, 8, 7])
        del bad["scores"]["payoff"]
        ctx, client = _mock_anthropic(bad, _resp([11, 8, 7, 7, 8, 8, 7]),
                                      _resp([8, 8, 7, 7, 8, 8, 7]))
        with ctx:
            result = drama_scorer.score_story(sid)
        self.assertEqual(client.messages.create.call_count, 3)
        self.assertEqual(result["quality_score"], 76)

    def test_long_story_prompt_keeps_head_marker_and_tail(self):
        raw = "HEAD" + "x" * 20000 + "y" * 9990 + "ENDING"
        sid = self._story(raw=raw)
        ctx, client = _mock_anthropic(_resp([8, 8, 7, 7, 8, 8, 7]))
        with ctx:
            drama_scorer.score_story(sid)
        prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
        self.assertIn("HEAD", prompt)
        self.assertIn("\n[...]\n", prompt)
        self.assertIn("ENDING", prompt)
        self.assertLess(len(prompt), len(raw))

    def test_score_all_pending_orders_by_source_score(self):
        low = self._story("low", "story low " * 10, source_score=1500)
        high = self._story("high", "story high " * 10, source_score=9000)
        done = self._story("done", "story done " * 10, source_score=99999)
        stories.update_status(done, "pending", rubric_score=5, quality_score=80)
        with patch.object(drama_scorer, "score_story", return_value={}) as mocked:
            drama_scorer.score_all_pending()
        self.assertEqual([c.args[0] for c in mocked.call_args_list], [high, low])


class TestV1Rollback(V2Base):
    def test_v1_still_scores_and_marks_story_as_scored(self):
        sid = self._story()
        reply = ('{"hook_3s":1,"stakes":1,"twist":1,"localizable":1,'
                 '"comment_bait":1,"safe":1,"reason":"good"}')
        ctx, _ = _mock_anthropic(reply)
        with patch.object(db.config, "DRAMA_SCORER_PROMPT_VERSION", "v1"), ctx:
            drama_scorer.score_story(sid)
        s = stories.get_story(sid)
        self.assertEqual(s["status"], "pending")
        self.assertEqual(s["rubric_score"], 6)
        # Rewriter và bộ đếm kho nhận biết "đã chấm" qua quality_score.
        self.assertEqual(s["quality_score"], 100)
        self.assertEqual(stories.count_scored_unused("drama"), 1)


class TestGetRanked(V2Base):
    def _approved(self, sid, quality, source_score):
        story_id = self._story(sid, f"body of {sid} " * 5, source_score=source_score)
        stories.update_status(story_id, "approved", quality_score=quality)
        return story_id

    def test_best_quality_first_then_source_score(self):
        a = self._approved("a", 72, 5000)
        b = self._approved("b", 90, 1000)
        c = self._approved("c", 81, 1000)
        d = self._approved("d", 81, 7000)
        legacy = self._approved("legacy", None, 99999)  # chưa chấm v2: xếp cuối
        ranked = [s["id"] for s in stories.get_ranked("approved", "drama")]
        self.assertEqual(ranked, [b, d, c, a, legacy])

    def test_render_picks_best_story_first(self):
        import main_drama
        self._approved("a", 72, 5000)
        best = self._approved("b", 90, 1000)
        self._approved("c", 81, 1000)
        for s in stories.get_ranked("approved", "drama"):
            stories.update_status(s["id"], "approved", rewritten_content=json.dumps(
                {"script": "x", "narrative_format": "narrative"}))
        rendered = []
        with patch.object(main_drama, "_render_budget", return_value=1), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_dispatch_stuck_videos"), \
             patch.object(main_drama, "_render_story",
                          side_effect=lambda story: rendered.append(story["id"]) or 1):
            main_drama.render_approved_stories(limit=1)
        self.assertEqual(rendered[:1], [best])


if __name__ == "__main__":
    unittest.main()
