"""Tests for drama Shorts covers: renderer, cover state/tick, alerts, sample generator.

All offline: Pexels, YouTube, Telegram and the clock are mocked.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PIL import Image

import config_drama
import storage.database as db
import storage.migrate as migrate
import storage.scheduled_posts as sp
import scheduler.post_scheduler as ps
from publisher import drama_cover as dc
from publisher import youtube_uploader as yu
from video import cover_renderer as cr
from video import cover_samples

DENIED_MSG = "The authenticated user doesn’t have permissions to upload and set custom video thumbnails"
T0 = datetime(2026, 7, 22, 12, 0, 0)
_REAL_GET_STATUS = yu.get_processing_status


class FakeHttpError(Exception):
    def __init__(self, status, reason, message):
        super().__init__(message)
        self.resp = SimpleNamespace(status=status)
        self.content = json.dumps({"error": {
            "code": status, "message": message,
            "errors": [{"message": message, "domain": "youtube.thumbnail", "reason": reason}],
        }}).encode()


def _bg(path, color=(120, 80, 160), size=(1200, 2000)):
    Image.new("RGB", size, color).save(path, "JPEG")
    return path


class TestRenderer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bg = _bg(os.path.join(self.tmp, "bg.jpg"))

    def _render(self, title, name="c.jpg"):
        return cr.render_cover(self.bg, title, os.path.join(self.tmp, name))

    def _assert_ok(self, info):
        with Image.open(info["path"]) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertGreaterEqual(im.width, 1080)
            self.assertGreaterEqual(im.height, 1920)
            self.assertEqual(im.width * 16, im.height * 9)
        x0, y0, x1, y1 = info["bounds"]
        sx0, sy0, sx1, sy1 = info["safe_rect"]
        self.assertEqual((sx0, sy0, sx1, sy1), (108, 192, 972, 1728))
        self.assertGreaterEqual(x0, sx0)
        self.assertGreaterEqual(y0, sy0)
        self.assertLessEqual(x1, sx1)
        self.assertLessEqual(y1, sy1)
        self.assertLessEqual(info["line_count"], 5)
        self.assertGreaterEqual(info["line_count"], 1)

    def test_short_title(self):
        info = self._render("Mẹ chồng giấu tôi")
        self._assert_ok(info)
        self.assertIsNone(info["badge"])
        self.assertEqual("".join(info["lines"]).replace(" ", ""), "Mẹchồnggiấutôi")

    def test_long_100_char_title_scales_and_wraps_at_words(self):
        title = ("Cô dâu bị đuổi khỏi nhà chồng đúng đêm giao thừa vì một lá thư "
                 "được giấu suốt hai mươi năm trời ấy")[:100].rstrip()
        self.assertGreaterEqual(len(title), 95)
        short = self._render("Mẹ chồng giấu tôi", "s.jpg")
        info = self._render(title)
        self._assert_ok(info)
        self.assertLess(info["font_size"], short["font_size"])
        self.assertEqual(" ".join(info["lines"]).split(), title.split())  # no word cut

    def test_accent_heavy_title(self):
        info = self._render("Ướt ượt ườn: Ếch ngồi đáy giếng, Ừ ử ữ ự ặ ẳ ẫ ậ ồ ổ ỗ ộ ớ ở ỡ ợ")
        self._assert_ok(info)

    def test_font_is_bold_ttf_when_available(self):
        info = self._render("Tiêu đề")
        if info["font_path"]:
            self.assertIn("bold", os.path.basename(info["font_path"]).lower())

    def test_part_badges_exact_and_title_unchanged(self):
        for i in (1, 2):
            info = self._render(f"Chuyện nhà (Phần {i}/2)", f"p{i}.jpg")
            self._assert_ok(info)
            self.assertEqual(info["badge"], f"PHẦN {i}/2")
            self.assertNotIn("Phần", " ".join(info["lines"]))
            self.assertEqual(info["title"], "Chuyện nhà")
        self.assertEqual(cr.split_part_title("A (Phần 2/2)"), ("A", (2, 2)))
        self.assertEqual(cr.split_part_title("A"), ("A", None))

    def test_darkened(self):
        self.bg = _bg(os.path.join(self.tmp, "white.jpg"), (255, 255, 255))
        info = self._render("X")
        with Image.open(info["path"]) as im:
            r, g, b = im.getpixel((5, 5))
        self.assertLess(r, 200)


class TestSampleGenerator(unittest.TestCase):
    def test_generates_three_exhibits_and_part_jpgs_deterministically(self):
        out1, out2 = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out1, True)
        self.addCleanup(shutil.rmtree, out2, True)
        p1 = cover_samples.generate(out1)
        cover_samples.generate(out2)
        self.assertEqual(set(p1), set(cover_samples.OUTPUT_NAMES))
        for name in ("cover_short.jpg", "cover_long.jpg", "cover_part_1.jpg", "cover_part_2.jpg"):
            with Image.open(p1[name]) as im:
                self.assertEqual((im.format, im.size), ("JPEG", (1080, 1920)))
        with Image.open(p1["cover_two_part_side_by_side.jpg"]) as im:
            self.assertGreater(im.width, 2 * 1080)
        for name in cover_samples.OUTPUT_NAMES:
            with open(os.path.join(out1, name), "rb") as a, open(os.path.join(out2, name), "rb") as b:
                self.assertEqual(a.read(), b.read(), name)


class CoverBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for target, value in (
            (dc, ("STATE_FILE", os.path.join(self.tmp, "state.json"))),
            (dc, ("COVER_DIR", os.path.join(self.tmp, "covers"))),
            (config_drama, ("DRAMA_COVER_ENABLED", True)),
        ):
            p = patch.object(target, *value)
            p.start()
            self.addCleanup(p.stop)
        self.videos = {}
        p = patch("storage.database.get_video", side_effect=lambda vid: self.videos.get(vid))
        p.start()
        self.addCleanup(p.stop)
        self.stills = []
        self.alerts = []
        self.sent = []
        self.status = {}
        self.set_errors = {}
        for obj, name, fn in (
            (dc, "search_stills", lambda q: list(self.stills)),
            (dc, "download_still", self._download),
            (dc, "extract_frame", lambda vp, out: bool(_bg(out, (10, 90, 10)))),
            (yu, "get_processing_status", self._get_status),
            (yu, "set_cover", self._set_cover),
        ):
            p = patch.object(obj, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        p = patch("notifier.telegram_bot.send_alert", side_effect=lambda t: self.alerts.append(t) or True)
        p.start()
        self.addCleanup(p.stop)

    def _download(self, url, out):
        _bg(out, (abs(hash(url)) % 200 + 30, 60, 90))
        return True

    def _get_status(self, service, yt_id):
        v = self.status.get(yt_id, "succeeded")
        if isinstance(v, Exception):
            raise v
        return v

    def _set_cover(self, service, yt_id, path):
        self.sent.append(yt_id)
        err = self.set_errors.get(yt_id)
        if err:
            raise err

    def add_video(self, vid, title="Chuyện nhà", story_id=None, track="drama"):
        self.videos[vid] = {"id": vid, "youtube_title": title, "story_id": story_id,
                            "track": track, "video_path": f"/x/{vid}.mp4",
                            "thumbnail_prompt": "family drama"}

    def publish(self, vid, yt_id, when=T0, channel="drama_youtube"):
        dc.mark_eligible(self.videos[vid], channel)
        return dc.on_published(vid, channel, yt_id, now=when)

    def tick(self, now):
        return dc.tick(now=now, service_factory=lambda ch: object())

    def entry(self, yt_id):
        return dc.load_state()["videos"][yt_id]


def photo(i):
    return {"id": i, "src": {"large2x": f"https://x/{i}.jpg"}}


class TestFlagOffAndEligibility(CoverBase):
    def test_off_does_nothing(self):
        config_drama.DRAMA_COVER_ENABLED = False
        self.add_video(1)
        self.assertFalse(dc.mark_eligible(self.videos[1], "drama_youtube"))
        self.assertFalse(dc.on_published(1, "drama_youtube", "YT1", now=T0))
        self.assertEqual(self.tick(T0 + timedelta(hours=1)),
                         {"sent": 0, "pending": 0, "denied": 0, "failed": 0, "expired": 0})
        self.assertFalse(os.path.exists(dc.STATE_FILE))
        self.assertFalse(os.path.exists(dc.COVER_DIR))
        self.assertEqual((self.sent, self.alerts), ([], []))

    def test_flag_default_is_off(self):
        import importlib.util
        env = {k: v for k, v in os.environ.items() if k != "DRAMA_COVER_ENABLED"}
        spec = importlib.util.spec_from_file_location("config_drama_fresh", config_drama.__file__)
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, env, clear=True):
            spec.loader.exec_module(mod)
        self.assertFalse(mod.DRAMA_COVER_ENABLED)

    def test_items_queued_before_flag_never_backfilled(self):
        self.add_video(1)
        config_drama.DRAMA_COVER_ENABLED = False
        dc.mark_eligible(self.videos[1], "drama_youtube")      # queued while OFF
        config_drama.DRAMA_COVER_ENABLED = True                # switched on later
        self.assertFalse(dc.on_published(1, "drama_youtube", "YT1", now=T0))
        self.assertEqual(self.tick(T0 + timedelta(hours=1))["sent"], 0)
        self.assertEqual(self.sent, [])

    def test_ai_and_non_drama_channels_not_eligible(self):
        self.add_video(1)
        self.assertFalse(self.publish(1, "YT1", channel="ai_youtube"))
        self.add_video(2, track="ai")
        self.assertFalse(self.publish(2, "YT2"))
        self.assertEqual(dc.load_state()["videos"], {})


class TestBackgrounds(CoverBase):
    def test_recent_background_avoided_when_alternative_exists(self):
        self.stills = [photo(1), photo(2)]
        self.add_video(1)
        self.add_video(2)
        self.publish(1, "YT1")
        self.tick(T0 + timedelta(minutes=5))
        self.publish(2, "YT2")
        self.tick(T0 + timedelta(minutes=10))
        recent = dc.load_state()["recent_backgrounds"]
        self.assertEqual(recent, ["pexels:1", "pexels:2"])

    def test_only_recent_candidate_still_used(self):
        self.stills = [photo(1)]
        for v in (1, 2):
            self.add_video(v)
            self.publish(v, f"YT{v}")
        self.tick(T0 + timedelta(minutes=5))
        self.assertEqual(dc.load_state()["recent_backgrounds"][-1], "pexels:1")
        self.assertEqual(self.entry("YT2")["status"], "succeeded")

    def test_only_last_ten_are_avoided(self):
        state = dc.load_state()
        state["recent_backgrounds"] = [f"pexels:{i}" for i in range(100, 111)]  # 11 entries
        dc.save_state(state)
        self.stills = [photo(100), photo(5)]  # 100 fell out of the last ten
        self.add_video(1)
        self.publish(1, "YT1")
        self.tick(T0 + timedelta(minutes=5))
        self.assertEqual(dc.load_state()["recent_backgrounds"][-1], "pexels:100")

    def _pick(self, rewritten, stills_for, state=None):
        """(queries searched, state) after picking a background for one story."""
        queries = []
        state = state or dc._empty_state()

        def search(q):
            queries.append(q)
            return stills_for(q)

        video = {"id": 7, "story_id": 3, "video_path": "/x/7.mp4"}
        with patch("storage.stories.get_story",
                   return_value={"rewritten_content": json.dumps(rewritten)}), \
             patch.object(dc, "search_stills", side_effect=search):
            dc._pick_background(state, video, "3")
        return queries, state

    STORY = {
        "thumbnail_prompt": "Cô gái trẻ đứng ở ban công căn hộ, tay cầm điện thoại, " * 3,
        "bg_queries": {"opening": ["hospital corridor night", "phone on table"],
                       "context": "wedding ring on table",
                       "turn": "rain on car window"},
    }

    def test_story_english_phrase_is_searched_first(self):
        queries, state = self._pick(self.STORY, lambda q: [photo(1)])
        self.assertEqual(queries, ["hospital corridor night"])
        self.assertEqual(state["recent_backgrounds"], ["pexels:1"])

    def test_empty_searches_fall_back_in_order_down_to_the_generic_mood(self):
        generic = dc.config.DRAMA_PHOTO_GENERIC_QUERY
        queries, state = self._pick(
            self.STORY, lambda q: [photo(9)] if q == generic else [])
        self.assertEqual(queries, ["hospital corridor night", "rain on car window",
                                   self.STORY["thumbnail_prompt"][:80].strip(), generic])
        self.assertEqual(state["recent_backgrounds"], ["pexels:9"])  # photo, not a frame

    def test_recent_photo_of_first_phrase_moves_on_to_the_next_phrase(self):
        state = dc._empty_state()
        state["recent_backgrounds"] = ["pexels:1"]
        queries, state = self._pick(
            self.STORY, lambda q: [photo(1)] if "hospital" in q else [photo(2)], state)
        self.assertEqual(queries, ["hospital corridor night", "rain on car window"])
        self.assertEqual(state["recent_backgrounds"][-1], "pexels:2")

    def test_story_without_phrases_uses_its_image_description(self):
        queries, _ = self._pick({"thumbnail_prompt": "empty fridge"}, lambda q: [])
        self.assertEqual(queries, ["empty fridge", dc.config.DRAMA_PHOTO_GENERIC_QUERY])

    def test_tick_does_not_drop_eligibility_saved_meanwhile(self):
        self.add_video(1)
        self.add_video(2)
        self.publish(1, "YT1")
        orig = yu.get_processing_status

        def status_and_enqueue(service, yt_id):
            dc.mark_eligible(self.videos[2], "drama_youtube")  # approval mid-tick
            return "succeeded"

        with patch.object(yu, "get_processing_status", side_effect=status_and_enqueue):
            self.tick(T0 + timedelta(minutes=5))
        self.assertTrue(dc.on_published(2, "drama_youtube", "YT2", now=T0))

    def test_frame_fallback_when_pexels_empty(self):
        self.add_video(1)
        self.publish(1, "YT1")
        self.tick(T0 + timedelta(minutes=5))
        self.assertEqual(dc.load_state()["recent_backgrounds"], ["frame:1"])
        with Image.open(self.entry("YT1")["cover_path"]) as im:
            self.assertEqual(im.size, (1080, 1920))
        self.assertEqual(self.entry("YT1")["status"], "succeeded")

    def test_multipart_parts_share_background_even_after_frame_fallback(self):
        self.add_video(1, "Chuyện nhà (Phần 1/2)", story_id=7)
        self.add_video(2, "Chuyện nhà (Phần 2/2)", story_id=7)
        self.publish(1, "YT1")
        self.tick(T0 + timedelta(minutes=5))          # part 1: Pexels empty -> frame
        self.stills = [photo(9)]                      # part 2 would find a Pexels still
        self.publish(2, "YT2", when=T0 + timedelta(days=1))
        self.tick(T0 + timedelta(days=1, minutes=5))
        st = dc.load_state()
        self.assertEqual(st["story_backgrounds"]["7"]["key"], "frame:1")
        self.assertEqual(st["recent_backgrounds"], ["frame:1"])
        self.assertEqual(self.entry("YT2")["status"], "succeeded")
        with Image.open(self.entry("YT1")["cover_path"]) as a, Image.open(self.entry("YT2")["cover_path"]) as b:
            self.assertEqual(a.getpixel((5, 5)), b.getpixel((5, 5)))

    def test_multipart_shared_background_overrides_recent_preference(self):
        self.stills = [photo(1), photo(2)]
        self.add_video(1, "T (Phần 1/2)", story_id=3)
        self.add_video(2, "T (Phần 2/2)", story_id=3)
        self.publish(1, "YT1")
        self.tick(T0 + timedelta(minutes=5))          # part 1 takes photo 1
        self.publish(2, "YT2", when=T0 + timedelta(minutes=6))
        self.tick(T0 + timedelta(minutes=10))         # photo 1 is "recent", photo 2 is free
        st = dc.load_state()
        self.assertEqual(st["story_backgrounds"]["3"]["key"], "pexels:1")
        self.assertEqual(st["recent_backgrounds"], ["pexels:1"])


class TestTick(CoverBase):
    def test_pending_then_sent_once_then_never_again(self):
        self.add_video(1)
        self.publish(1, "YT1")
        self.status["YT1"] = "processing"
        self.assertEqual(self.tick(T0 + timedelta(minutes=5))["pending"], 1)
        self.assertEqual(self.sent, [])
        self.status["YT1"] = "succeeded"
        self.assertEqual(self.tick(T0 + timedelta(minutes=10))["sent"], 1)
        self.assertEqual(self.sent, ["YT1"])
        self.assertEqual(self.entry("YT1")["status"], "succeeded")
        for m in (15, 20, 600):
            self.tick(T0 + timedelta(minutes=m))
        self.assertEqual(self.sent, ["YT1"])

    def test_hard_24h_window(self):
        self.add_video(1)
        self.publish(1, "YT1")
        self.status["YT1"] = "processing"
        self.tick(T0 + timedelta(hours=23, minutes=59))
        self.assertEqual(self.entry("YT1")["status"], "pending")
        self.status["YT1"] = "succeeded"
        self.assertEqual(self.tick(T0 + timedelta(hours=24, minutes=1))["expired"], 1)
        self.assertEqual(self.entry("YT1")["status"], "expired")
        self.tick(T0 + timedelta(hours=25))
        self.assertEqual(self.sent, [])

    def test_failure_of_one_video_does_not_block_others(self):
        for v in (1, 2, 3):
            self.add_video(v)
            self.publish(v, f"YT{v}")
        self.status["YT1"] = RuntimeError("boom")
        self.status["YT2"] = "processing"
        summary = self.tick(T0 + timedelta(minutes=5))
        self.assertEqual(self.sent, ["YT3"])
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(self.entry("YT1")["status"], "pending")
        self.assertEqual(self.entry("YT2")["status"], "pending")

    def test_render_failure_never_changes_publish_and_retries(self):
        self.add_video(1)
        self.publish(1, "YT1")
        with patch.object(dc, "extract_frame", return_value=False):
            self.tick(T0 + timedelta(minutes=5))
        self.assertEqual(self.entry("YT1")["status"], "pending")
        self.assertEqual(self.sent, [])
        self.tick(T0 + timedelta(minutes=10))
        self.assertEqual(self.entry("YT1")["status"], "succeeded")

    def test_get_processing_status_reads_videos_list(self):
        calls = []

        class Req:
            def execute(self_inner):
                return {"items": [{"processingDetails": {"processingStatus": "succeeded"}}]}

        class Vids:
            def list(self_inner, **kw):
                calls.append(kw)
                return Req()

        class Svc:
            def videos(self_inner):
                return Vids()

        self.assertEqual(_REAL_GET_STATUS(Svc(), "YT1"),
                         "succeeded")
        self.assertEqual(calls, [{"part": "processingDetails", "id": "YT1"}])


class TestPermissionAlerts(CoverBase):
    def setUp(self):
        super().setUp()
        self.denied = FakeHttpError(403, "forbidden", DENIED_MSG)

    def _run(self, vid, yt, minute):
        self.add_video(vid)
        self.publish(vid, yt, when=T0 + timedelta(minutes=minute))
        return self.tick(T0 + timedelta(minutes=minute + 5))

    def test_classifier_requires_status_reason_and_message(self):
        self.assertTrue(yu.is_thumbnail_permission_denied(self.denied))
        self.assertTrue(yu.is_thumbnail_permission_denied(FakeHttpError(
            403, "forbidden", DENIED_MSG.replace("’", "'"))))
        for err in (FakeHttpError(403, "forbidden", "Forbidden"),
                    FakeHttpError(403, "quotaExceeded", DENIED_MSG),
                    FakeHttpError(401, "forbidden", DENIED_MSG),
                    FakeHttpError(400, "invalidImage", "Invalid image"),
                    ConnectionError("down")):
            self.assertFalse(yu.is_thumbnail_permission_denied(err))

    def test_denied_videos_each_try_once_one_alert_published_stays(self):
        self.set_errors = {"YT1": self.denied, "YT2": self.denied}
        s1 = self._run(1, "YT1", 0)
        s2 = self._run(2, "YT2", 30)
        self.assertEqual((s1["denied"], s2["denied"]), (1, 1))
        self.assertEqual(self.sent, ["YT1", "YT2"])
        self.assertEqual(len(self.alerts), 1)
        text = self.alerts[0]
        from channels import get_channel
        self.assertIn(get_channel("drama_youtube")["name"], text)
        self.assertIn(DENIED_MSG, text)
        self.assertIn("https://youtube.com/verify", text)
        self.assertEqual(self.entry("YT1")["status"], "denied")
        self.tick(T0 + timedelta(hours=2))
        self.assertEqual(self.sent, ["YT1", "YT2"])   # terminal, no retry

    def test_success_resets_alert_state(self):
        self.set_errors = {"YT1": self.denied}
        self._run(1, "YT1", 0)
        self._run(2, "YT2", 30)                        # success
        self.set_errors = {"YT3": self.denied}
        self._run(3, "YT3", 60)
        self.assertEqual(len(self.alerts), 2)

    def test_unrelated_errors_never_alert(self):
        errors = {
            "YT1": FakeHttpError(403, "forbidden", "Forbidden"),
            "YT2": ConnectionError("network down"),
            "YT3": FakeHttpError(403, "quotaExceeded", "quota"),
            "YT4": FakeHttpError(400, "invalidImage", "Invalid image"),
        }
        self.set_errors = errors
        for i, yt in enumerate(errors, 1):
            self._run(i, yt, i * 10)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.entry("YT4")["status"], "failed")   # bad image terminal
        self.assertEqual(self.entry("YT2")["status"], "pending")  # transient -> retry later
        self.assertNotIn("Authorization", json.dumps(dc.load_state()))


class TestSchedulerIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        p.start()
        self.addCleanup(p.stop)
        db.init_db()
        migrate.migrate_up()
        for target, value in (
            (dc, ("STATE_FILE", os.path.join(self.tmp, "state.json"))),
            (dc, ("COVER_DIR", os.path.join(self.tmp, "covers"))),
        ):
            q = patch.object(target, *value)
            q.start()
            self.addCleanup(q.stop)

    def _vid(self):
        return db.insert_video(video_type="short", script_text="x", track="drama",
                               destination="drama_youtube")

    def test_flag_off_leaves_scheduler_untouched(self):
        with patch.object(config_drama, "DRAMA_COVER_ENABLED", False), \
                patch.object(dc, "tick") as tick:
            vid = self._vid()
            post = ps.schedule_video(vid, "drama_youtube", now=T0)
            self.assertIsNotNone(post)
            with patch.object(ps, "_dispatch", return_value=(True, "https://youtu.be/YT1", "YT1")), \
                    patch.object(ps, "_notify_published_safe"):
                summary = ps.run_tick(now=datetime.fromisoformat(post["scheduled_at"]))
            self.assertEqual(summary["uploaded"], 1)
            tick.assert_not_called()
            self.assertFalse(os.path.exists(dc.STATE_FILE))

    def test_publish_once_cover_once_and_cover_errors_do_not_affect_publish(self):
        with patch.object(config_drama, "DRAMA_COVER_ENABLED", True), \
                patch.object(dc, "_default_service", return_value=object()), \
                patch.object(dc, "search_stills", return_value=[]), \
                patch.object(dc, "extract_frame", side_effect=lambda v, o: bool(_bg(o))), \
                patch.object(yu, "get_processing_status", side_effect=["processing", "succeeded", "succeeded"]), \
                patch.object(yu, "set_cover") as set_cover:
            vid = self._vid()
            post = ps.schedule_video(vid, "drama_youtube", now=T0)
            due = datetime.fromisoformat(post["scheduled_at"])
            with patch.object(ps, "_dispatch", return_value=(True, "https://youtu.be/YT1", "YT1")) as disp, \
                    patch.object(ps, "_notify_published_safe"):
                self.assertEqual(ps.run_tick(now=due)["uploaded"], 1)   # tick 1: pending
                set_cover.assert_not_called()
                ps.run_tick(now=due + timedelta(minutes=5))             # tick 2: send
                ps.run_tick(now=due + timedelta(minutes=10))            # tick 3: no resend
                self.assertEqual(disp.call_count, 1)
            self.assertEqual(set_cover.call_count, 1)
            self.assertEqual(sp.get_post(post["id"])["status"], "done")
            self.assertEqual(db.get_video(vid)["status"], "published")

    def test_cover_hook_swallows_errors(self):
        with patch.object(config_drama, "DRAMA_COVER_ENABLED", True), \
                patch.object(dc, "tick", side_effect=RuntimeError("x")):
            self.assertIsNone(ps._cover_hook("tick", now=T0))


if __name__ == "__main__":
    unittest.main()
