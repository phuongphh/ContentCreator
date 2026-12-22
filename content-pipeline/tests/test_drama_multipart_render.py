"""Part B — rendering and queueing multi-part stories (all external services mocked)."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config_drama
import main_drama
import storage.database as db
try:
    from tests.test_main_drama import RenderBase
except ImportError:  # run from inside the tests directory
    from test_main_drama import RenderBase

QUESTION = "Theo bạn, cô con dâu đúng hay mẹ chồng đúng?"
CLIFF = "Và rồi cánh cửa bật mở, người đứng đó là"
RECAP = "Ở phần trước, Lan phát hiện chồng giấu tiền."


def _rewrite(total=2):
    parts = []
    for i in range(1, total + 1):
        part = {"part": i, "total": total, "hook": RECAP if i > 1 else f"Mở đầu {i}",
                "recap": RECAP if i > 1 else "",
                "script": (RECAP + " " if i > 1 else "") + f"Diễn biến phần {i}.",
                "beats": {}, "opening_candidates": []}
        if i < total:
            part["cliffhanger"] = CLIFF
            part["script"] += "\n\n" + CLIFF
        else:
            part["question"] = {"text": QUESTION}
            part["script"] += "\n\n" + QUESTION
        parts.append(part)
    return {"title": "Chuyện nhà chồng", "hook": parts[0]["hook"], "script": parts[0]["script"],
            "vn_commentary": "", "vn_reactions": "", "thumbnail_prompt": "t",
            "tags": ["drama"], "narrative_format": "narrative", "v3": True,
            "multipart": True, "total_parts": total, "parts": parts}


class MultipartRenderBase(RenderBase):
    def setUp(self):
        super().setUp()
        self.tts_ok = True
        self.dispatched = []
        for target, value in ((config_drama, ("DRAMA_MULTIPART_ENABLED", True)),
                              (config_drama, ("DRAMA_CATEGORY_PLAN_ENABLED", False)),
                              (db.config, ("VIDEO_OUTPUT_DIR", self.tmp))):
            p = patch.object(target, *value)
            p.start()
            self.addCleanup(p.stop)
        cta = patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", "Follow để nghe chuyện đời mỗi ngày")
        cta.start()
        self.addCleanup(cta.stop)

    def _fake_tts(self, text, track, output_path):
        if not self.tts_ok:
            return None
        with open(output_path, "wb") as f:
            f.write(b"audio")
        return output_path

    def _fake_srt(self, text, duration, output_path):
        with open(output_path, "w") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nx\n")
        return output_path

    def _fake_compose(self, audio, srt, output_path, **kwargs):
        with open(output_path, "wb") as f:
            f.write(b"video")
        return output_path

    scheduled = True

    def _render_all(self, budget=lambda limit: limit, limit=1):
        def dispatch(video_id):
            self.dispatched.append(video_id)
            return True

        with patch("video.tts_client.synthesize_for_track", side_effect=self._fake_tts), \
             patch("video.tts_client.get_audio_duration", return_value=60.0), \
             patch("video.subtitle_generator.generate_srt", side_effect=self._fake_srt), \
             patch("video.drama_composer.compose_drama_video", side_effect=self._fake_compose), \
             patch("video.image_generator.generate_illustration", return_value=None), \
             patch("notifier.review_bot.auto_dispatch", side_effect=dispatch), \
             patch.object(main_drama, "_part_scheduled", side_effect=lambda vid: self.scheduled), \
             patch.object(main_drama, "_render_budget", side_effect=budget), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_dispatch_stuck_videos"):
            return main_drama.render_approved_stories(limit=limit)

    def _story_videos(self, story_id):
        return sorted(db.get_videos_by_story(story_id), key=lambda v: v["id"])


class TestMultipartRender(MultipartRenderBase):
    def test_two_part_story_makes_two_ordered_videos(self):
        story = self._make_story(rewritten=_rewrite(2))
        created = self._render_all()
        self.assertEqual(len(created), 2)
        self.assertEqual(self.dispatched, created)  # dispatched (hence slotted) in part order
        first, second = (db.get_video(v) for v in created)
        self.assertIn("(Phần 1/2)", first["youtube_title"])
        self.assertIn("(Phần 2/2)", second["youtube_title"])
        text1 = first["script_text"]
        self.assertIn(CLIFF, text1)
        self.assertIn("Phần tiếp theo ngày mai, follow để không bỏ lỡ.", text1)
        self.assertGreater(text1.index("Phần tiếp theo"), text1.index(CLIFF))
        self.assertNotIn(QUESTION, text1)
        self.assertNotIn("Follow để nghe chuyện đời", text1)
        text2 = second["script_text"]
        self.assertIn(QUESTION, text2)
        self.assertNotIn("Phần tiếp theo ngày mai", text2)
        self.assertIn("Follow để nghe chuyện đời", text2)
        self.assertEqual(text2.count(RECAP), 1)
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "produced")

    def test_teaser_is_configurable(self):
        self._make_story(rewritten=_rewrite(2))
        with patch.object(config_drama, "DRAMA_MULTIPART_TEASER", "Mai xem tiếp nhé, follow đi."):
            created = self._render_all()
        self.assertIn("Mai xem tiếp nhé, follow đi.", db.get_video(created[0])["script_text"])

    def test_switch_off_renders_one_video_from_part_one(self):
        story = self._make_story(rewritten=_rewrite(2))
        with patch.object(config_drama, "DRAMA_MULTIPART_ENABLED", False):
            created = self._render_all()
        self.assertEqual(len(created), 1)
        self.assertNotIn("(Phần", db.get_video(created[0])["youtube_title"])
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "produced")

    def test_failed_part_is_retried_alone_and_story_produced_after(self):
        story = self._make_story(rewritten=_rewrite(2))
        calls = {"n": 0}
        original = self._fake_tts

        def flaky(text, track, output_path):
            calls["n"] += 1
            return None if calls["n"] == 2 else original(text, track, output_path)

        self.tts_ok = True
        with patch.object(self, "_fake_tts", side_effect=flaky):
            first_run = self._render_all()
        from storage.stories import get_story
        self.assertEqual(len(first_run), 1)
        self.assertEqual(get_story(story["id"])["status"], "approved")
        statuses = [(v["youtube_title"][-9:], v["status"]) for v in self._story_videos(story["id"])]
        self.assertEqual(statuses[1][1], "failed")

        second_run = self._render_all()
        self.assertEqual(len(second_run), 1)
        self.assertIn("(Phần 2/2)", db.get_video(second_run[0])["youtube_title"])
        self.assertNotIn(first_run[0], second_run)
        self.assertEqual(get_story(story["id"])["status"], "produced")
        # Part 1 was never rendered again.
        titles = [v["youtube_title"] for v in self._story_videos(story["id"])
                  if v["status"] != "failed"]
        self.assertEqual(len(titles), 2)

    def test_one_free_slot_starts_a_single_part_story_instead(self):
        multi = self._make_story(rewritten=_rewrite(2), status="approved")
        from storage.stories import insert_story, update_status, get_story
        single_id = insert_story("reddit", "single-1", "raw single")
        update_status(single_id, "approved", rewritten_content=json.dumps(
            {"title": "Truyện lẻ", "hook": "Mở", "script": "Nội dung truyện lẻ.",
             "tags": ["drama"], "thumbnail_prompt": "t"}))
        created = self._render_all(budget=lambda limit: min(limit, 1))
        self.assertEqual(len(created), 1)
        self.assertEqual(db.get_video(created[0])["story_id"], single_id)
        self.assertEqual(self._story_videos(multi["id"]), [])
        self.assertEqual(get_story(multi["id"])["status"], "approved")

    def test_unscheduled_part_blocks_next_part(self):
        story = self._make_story(rewritten=_rewrite(2))
        self.scheduled = False
        first_run = self._render_all()
        self.assertEqual(len(first_run), 1)
        self.assertEqual(self.dispatched, first_run)

    def test_draft_part_blocks_later_parts(self):
        story = self._make_story(rewritten=_rewrite(2))
        created = self._render_all()
        db.update_video_status(created[0], "draft")
        from storage.stories import update_status
        update_status(story["id"], "approved")
        self.assertEqual(main_drama._missing_parts(
            {"id": story["id"], "rewritten_content": json.dumps(_rewrite(2))}), [])
        # No later part is rendered while part 1 is an unresolved draft.
        db.update_video_status(created[1], "failed")
        self.assertEqual(main_drama._missing_parts(
            {"id": story["id"], "rewritten_content": json.dumps(_rewrite(2))}), [])

    def test_three_parts_need_three_slots(self):
        self._make_story(rewritten=_rewrite(3))
        self.assertEqual(self._render_all(budget=lambda limit: min(limit, 2)), [])
        self.assertEqual(len(self._render_all()), 3)


class TestMultipartRealQueue(MultipartRenderBase):
    """Real dispatch and real YouTube queue; only TTS/ffmpeg/Telegram are stubbed."""

    def test_retaliation_parts_take_wednesday_then_thursday_and_be_mc_sees_part(self):
        from datetime import datetime
        from notifier import telegram_bot
        from scheduler.post_scheduler import CADENCE, free_slots
        from storage import scheduled_posts
        from storage.stories import insert_story, update_status

        def add(source_id, category, score, rewrite):
            sid = insert_story("reddit", source_id, "raw " + source_id)
            update_status(sid, "approved", category=category, quality_score=score,
                          rewritten_content=json.dumps(rewrite, ensure_ascii=False))
            return sid

        multi = add("multi", "tra_dua", 82, _rewrite(2))
        # Higher score, but not Wednesday's category; and Thursday's own category.
        add("romance", "tinh_cam", 95, {"title": "Tình", "hook": "h", "script": "s", "tags": ["x"]})
        add("office", "cong_so", 90, {"title": "Sếp", "hook": "h", "script": "s", "tags": ["x"]})

        # Fill the queue so that the next free slot is a Wednesday.
        slots = free_slots("drama_youtube", CADENCE[("drama_youtube", "drama", "short")],
                           datetime.now(), days=16)
        wed = next(i for i, d in enumerate(slots) if d.weekday() == 2)
        for slot in slots[:wed]:
            filler = db.insert_video(video_type="short", script_text="x", track="drama")
            scheduled_posts.insert_post(filler, "drama_youtube",
                                        slot.strftime("%Y-%m-%d %H:%M:%S"))

        captions = []
        with patch("video.tts_client.synthesize_for_track", side_effect=self._fake_tts), \
             patch("video.tts_client.get_audio_duration", return_value=60.0), \
             patch("video.subtitle_generator.generate_srt", side_effect=self._fake_srt), \
             patch("video.drama_composer.compose_drama_video", side_effect=self._fake_compose), \
             patch("video.image_generator.generate_illustration", return_value=None), \
             patch.object(config_drama, "DRAMA_CATEGORY_PLAN_ENABLED", True), \
             patch.object(config_drama, "DRAMA_CATEGORY_WEEKLY", ""), \
             patch.object(main_drama, "_render_budget", side_effect=lambda limit: limit), \
             patch.object(telegram_bot.config, "TELEGRAM_BOT_TOKEN", "t"), \
             patch.object(telegram_bot.config, "TELEGRAM_TIKTOK_CHAT_ID", "1"), \
             patch.object(telegram_bot, "_send_text_chunks", return_value=True), \
             patch.object(telegram_bot, "_send_text", return_value=True), \
             patch.object(telegram_bot, "_send_video_file",
                          side_effect=lambda path, caption, **kw: captions.append(caption) or 1):
            created = main_drama.render_approved_stories(limit=1)

        self.assertEqual([db.get_video(v)["story_id"] for v in created], [multi, multi])
        posted = [datetime.fromisoformat(
            scheduled_posts.find_active(v, "drama_youtube")["scheduled_at"]) for v in created]
        self.assertEqual([d.weekday() for d in posted], [2, 3])
        self.assertEqual((posted[1].date() - posted[0].date()).days, 1)
        self.assertEqual(len(captions), 2)
        self.assertIn("(Phần 1/2)", captions[0])
        self.assertIn("(Phần 2/2)", captions[1])


class TestPartViewAndMarkers(unittest.TestCase):
    def test_long_title_keeps_part_marker_within_youtube_limit(self):
        title = main_drama._part_title("chữ " * 40, 2, 3)
        self.assertLessEqual(len(title), 100)
        self.assertTrue(title[:100].endswith("(Phần 2/3)"))
        self.assertEqual(main_drama._part_title("Chuyện nhà", 1, 2), "Chuyện nhà (Phần 1/2)")

    def test_each_part_uses_its_own_clip_queries(self):
        rewrite = _rewrite(2)
        rewrite["bg_queries"] = {"opening": "rainy window"}
        rewrite["parts"][0]["bg_queries"] = {"opening": "rainy window"}
        rewrite["parts"][1]["bg_queries"] = {"opening": "hospital corridor"}
        self.assertEqual(main_drama._part_view(rewrite, 2, 2)["bg_queries"],
                         {"opening": "hospital corridor"})
        del rewrite["parts"][1]["bg_queries"]
        self.assertIsNone(main_drama._part_view(rewrite, 2, 2)["bg_queries"])

    def test_part_titles_are_parsed_back(self):
        m = main_drama.PART_TITLE_RE.search("Chuyện nhà chồng (Phần 2/3)")
        self.assertEqual((m.group(1), m.group(2)), ("2", "3"))
        self.assertIsNone(main_drama.PART_TITLE_RE.search("Chuyện nhà chồng"))

    def test_non_final_view_has_teaser_and_no_question(self):
        view = main_drama._part_view(_rewrite(2), 1, 2)
        self.assertEqual(view["vn_commentary"], config_drama.DRAMA_MULTIPART_TEASER)
        self.assertNotIn("question", view)
        final = main_drama._part_view(_rewrite(2), 2, 2)
        self.assertEqual(final["question"]["text"], QUESTION)
        self.assertEqual(final["vn_commentary"], "")


if __name__ == "__main__":
    unittest.main()
