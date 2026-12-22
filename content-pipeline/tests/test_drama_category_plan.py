"""Part B (weekday category plan) — offline tests; no network, no model calls."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config_drama
import main_drama
import storage.database as db
import storage.migrate as migrate
from processors import drama_categories as cats
from processors import drama_rewriter
from storage.stories import get_story, insert_story, update_status

MON, WED, SUN = date(2026, 7, 6), date(2026, 7, 8), date(2026, 7, 12)


class CategoryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patch = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        self._patch.start()
        self._flag = patch.object(config_drama, "DRAMA_CATEGORY_PLAN_ENABLED", True)
        self._flag.start()
        db.init_db()
        migrate.migrate_up()
        self.n = 0

    def tearDown(self):
        self._flag.stop()
        self._patch.stop()

    def story(self, category, score, status="pending", written=False, hint=None):
        self.n += 1
        sid = insert_story("reddit", f"cat-{self.n}", f"Câu chuyện số {self.n} " * 5,
                           metadata={"scoring": {"format_hint": hint}} if hint else None)
        fields = {"quality_score": score, "category": category}
        if written:
            fields["rewritten_content"] = json.dumps({"title": "t"})
        update_status(sid, status, **fields)
        return sid


class TestSchedule(unittest.TestCase):
    def test_default_plan(self):
        expected = ["tinh_cam", "gia_dinh", "tra_dua", "cong_so", "ai_sai",
                    "gia_dinh", "tinh_cam"]
        self.assertEqual([cats.category_schedule()[i] for i in range(7)], expected)
        self.assertEqual(cats.category_for_date(SUN), "tinh_cam")
        self.assertEqual(cats.category_for_date(WED), "tra_dua")

    def test_env_override(self):
        with patch.object(config_drama, "DRAMA_CATEGORY_WEEKLY", "wed=cong_so,sun=ai_sai"):
            self.assertEqual(cats.category_for_date(WED), "cong_so")
            self.assertEqual(cats.category_for_date(SUN), "ai_sai")
            self.assertEqual(cats.category_for_date(MON), "tinh_cam")

    def test_flag_default_off(self):
        self.assertFalse(os.getenv("DRAMA_CATEGORY_PLAN_ENABLED"))
        self.assertFalse(config_drama.DRAMA_CATEGORY_PLAN_ENABLED)

    def test_hashtags(self):
        self.assertEqual(cats.category_hashtag("tinh_cam"), "#ChuyenTinhCam")
        self.assertEqual(cats.category_hashtag("gia_dinh"), "#ChuyenGiaDinh")
        self.assertEqual(cats.category_hashtag("tra_dua"), "#TraDua")
        self.assertEqual(cats.category_hashtag("cong_so"), "#ChuyenCongSo")
        self.assertEqual(cats.category_hashtag("ai_sai"), "#AiSai")
        self.assertEqual(cats.category_hashtag("khac"), "")


class TestUpcomingSlotsClock(CategoryBase):
    def test_uses_scheduler_clock_not_bg_now(self):
        import scheduler.post_scheduler as ps
        captured = {}

        def fake_free(dest, specs, now, days=30):
            captured["now"] = now
            return []

        with patch.object(ps, "free_slots", side_effect=fake_free), \
             patch.object(main_drama, "_bg_now",
                          return_value=datetime(2000, 1, 1, 13)):
            main_drama._upcoming_post_days(1)
        self.assertIsNone(captured["now"].tzinfo)
        self.assertNotEqual(captured["now"].year, 2000)


class TestRenderSelection(CategoryBase):
    def _render(self, slot, summary):
        with patch.object(main_drama, "_render_budget", side_effect=lambda l: l), \
             patch.object(main_drama, "_dispatch_stuck_videos"), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_upcoming_post_days",
                          return_value=[datetime(slot.year, slot.month, slot.day, 12)]), \
             patch.object(main_drama, "_render_story", return_value=1) as render:
            main_drama.render_approved_stories(limit=1, summary=summary)
        return render

    def test_wednesday_prefers_retaliation_over_higher_romance(self):
        self.story("tinh_cam", 95, "approved", True)
        want = self.story("tra_dua", 70, "approved", True)
        summary = {}
        render = self._render(WED, summary)
        self.assertEqual(render.call_args.args[0]["id"], want)
        self.assertNotIn("category_notes", summary)

    def test_missing_category_falls_back_and_reports(self):
        best = self.story("tinh_cam", 95, "approved", True)
        self.story("gia_dinh", 60, "approved", True)
        summary = {}
        render = self._render(WED, summary)
        self.assertEqual(render.call_args.args[0]["id"], best)
        self.assertTrue(any("thiếu truyện chuyên mục trả đũa" in n
                            for n in summary["category_notes"]))

    def test_slot_not_advanced_when_video_not_scheduled(self):
        """Queue state decides the slot: an unscheduled video leaves it free."""
        self.story("tra_dua", 90, "approved", True)
        self.story("tra_dua", 80, "approved", True)
        calls = []

        def fake_slots(count):
            calls.append(count)
            return [datetime(WED.year, WED.month, WED.day, 12)]

        with patch.object(main_drama, "_render_budget", side_effect=lambda l: l), \
             patch.object(main_drama, "_dispatch_stuck_videos"), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_upcoming_post_days", side_effect=fake_slots), \
             patch.object(main_drama, "_render_story", return_value=1):
            main_drama.render_approved_stories(limit=2, summary={})
        self.assertEqual(calls, [1, 1])

    def test_sunday_uses_sunday_category(self):
        self.story("gia_dinh", 99, "approved", True)
        want = self.story("tinh_cam", 50, "approved", True)
        render = self._render(SUN, {})
        self.assertEqual(render.call_args.args[0]["id"], want)


class TestCategoryStockWriting(CategoryBase):
    def test_writes_top_family_story_only(self):
        self.story("tra_dua", 80, "approved", True)
        self.story("tra_dua", 80, "approved", True)
        self.story("gia_dinh", 75)
        top = self.story("gia_dinh", 88)
        self.story("gia_dinh", 80)
        with patch.object(drama_rewriter, "rewrite_story",
                          return_value={"ok": 1}) as rw:
            out = drama_rewriter.rewrite_for_category_stock()
        self.assertEqual([c.args[0] for c in rw.call_args_list], [top])
        self.assertEqual(out["written"], {"gia_dinh": top})

    def test_full_stock_writes_nothing(self):
        for cat in cats.scheduled_categories():
            for _ in range(2):
                self.story(cat, 80, "approved", True)
            self.story(cat, 90)  # pending candidate must stay untouched
        with patch.object(drama_rewriter, "rewrite_story") as rw, \
             patch.object(drama_rewriter.anthropic, "Anthropic") as client:
            out = drama_rewriter.rewrite_for_category_stock()
        rw.assert_not_called()
        client.assert_not_called()
        self.assertEqual(out["written"], {})

    def test_stock_threshold_configurable(self):
        self.story("tra_dua", 80, "approved", True)
        cand = self.story("tra_dua", 70)
        with patch.object(config_drama, "DRAMA_CATEGORY_STOCK_MIN", 1), \
             patch.object(drama_rewriter, "rewrite_story") as rw:
            drama_rewriter.rewrite_for_category_stock()
        self.assertNotIn(cand, [c.args[0] for c in rw.call_args_list])


class TestStyleHint(CategoryBase):
    def test_debate_hint_beats_rotation(self):
        sid = self.story("tra_dua", 80, hint="debate")
        # Rotation position 1 is "narrative" on a fresh DB.
        with patch.object(config_drama, "DRAMA_V3_ENABLED", True), \
             patch("processors.drama_writer_v3.write_story_v3",
                   return_value=("retry", None)) as write:
            drama_rewriter.rewrite_story(sid)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[1], "debate")

    def test_missing_hint_is_narrative(self):
        self.assertEqual(cats.style_hint({"metadata": None}), "narrative")
        self.assertEqual(cats.style_hint(
            {"metadata": {"scoring": {"format_hint": "weird"}}}), "narrative")


class TestSummaryAndMetadata(CategoryBase):
    def test_summary_reports_category_stock(self):
        with patch("notifier.telegram_bot.send_alert") as send:
            main_drama._send_summary_safe({
                "errors": [], "category_stock": {"tinh_cam": 2, "gia_dinh": 0},
                "category_notes": ["thiếu truyện chuyên mục trả đũa cho ngày X"]})
        text = send.call_args.args[0]
        self.assertIn("tình cảm 2", text)
        self.assertIn("gia đình 0", text)
        self.assertIn("thiếu truyện chuyên mục trả đũa", text)

    def _render_with_category(self, category, bg_day, bg_enabled=False, captured=None):
        sid = self.story(category, 80, "approved", True)
        update_status(sid, "approved", rewritten_content=json.dumps({
            "title": "Tiêu đề", "hook": "Móc câu", "script": "Nội dung chính",
            "vn_commentary": "Bình luận", "thumbnail_prompt": "p", "tags": ["drama"]}))
        story = get_story(sid)

        def fake_tts(text, track, path):
            open(path, "wb").write(b"a")
            return path

        def fake_srt(text, duration, path):
            open(path, "w").write("1\n")
            return path

        def fake_compose(audio, srt, out, **kw):
            if captured is not None:
                captured.update(kw)
                if "bg_report" in kw:  # clip arm: every scene fell back to a photo
                    kw["bg_report"]["scenes"] = [{"source": "photo"}] * 5
            open(out, "wb").write(b"v")
            return out

        when = datetime(2026, 7, bg_day, 12)
        with patch.object(db.config, "VIDEO_OUTPUT_DIR", self.tmp), \
             patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", bg_enabled), \
             patch.object(main_drama, "_bg_now", return_value=when), \
             patch("video.tts_client.synthesize_for_track", side_effect=fake_tts), \
             patch("video.tts_client.get_audio_duration", return_value=60.0), \
             patch("video.subtitle_generator.generate_srt", side_effect=fake_srt), \
             patch("video.drama_composer.compose_drama_video", side_effect=fake_compose), \
             patch("video.image_generator.generate_illustration", return_value=None), \
             patch("notifier.review_bot.auto_dispatch", return_value=True):
            return db.get_video(main_drama._render_story(story))

    def test_hashtag_in_description_and_tiktok_tags(self):
        video = self._render_with_category("tra_dua", 8)
        self.assertIn("#TraDua", video["youtube_description"])
        self.assertIn("#TraDua", video["tiktok_hashtags"])

    def test_other_category_has_no_hashtag(self):
        video = self._render_with_category("khac", 8)
        self.assertNotIn("#", video["youtube_description"])

    def test_clip_arm_uses_curation_and_records_report_photo_arm_does_not(self):
        from processors.drama_clip_curator import load_report
        clip_kw, photo_kw = {}, {}
        clip_video = self._render_with_category("khac", 8, True, clip_kw)
        photo_video = self._render_with_category("khac", 9, True, photo_kw)
        self.assertTrue(clip_kw["curate_clips"])
        self.assertEqual(len(clip_kw["scene_queries"]), 5)
        self.assertEqual(len(clip_kw["scene_contexts"]), 5)
        rep = load_report(clip_video["video_path"])
        self.assertEqual((rep["clip_scenes"], rep["scenes_total"]), (0, 5))
        self.assertEqual(clip_video["experiment_arm"], "clip")  # grouping unchanged
        self.assertNotIn("curate_clips", photo_kw)
        self.assertNotIn("scene_queries", photo_kw)
        self.assertIsNone(load_report(photo_video["video_path"]))

    def test_bg_experiment_label_unchanged_with_flag_on_and_off(self):
        self.assertEqual(main_drama.BG_EXPERIMENT_ID, "drama_bg_video")
        for flag in (True, False):
            with patch.object(config_drama, "DRAMA_CATEGORY_PLAN_ENABLED", flag), \
                 patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", True):
                self.assertEqual(main_drama.bg_experiment_arm(datetime(2026, 7, 9)), "photo")
                self.assertEqual(main_drama.bg_experiment_arm(datetime(2026, 7, 8)), "clip")


if __name__ == "__main__":
    unittest.main()
