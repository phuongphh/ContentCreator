from __future__ import annotations

"""Drama "clip background" experiment (drama_bg_video) — all offline."""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config
import config_drama
import processors.drama_writer_v3 as w3
from processors.drama_bg_queries import (
    clean_bg_query, extract_bg_queries, scene_queries,
)
import video.pexels_downloader as pd
from video import drama_composer as dc
from video.drama_composer import build_drama_scene_reel, build_scene_segment_command
from video.templates.drama import DRAMA_SHORTS_TEMPLATE

def _draft(words=200):
    return {
        "title": "Chuyện nhà chồng",
        "openings": [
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


def _dlg_draft():
    d = _draft()
    d.pop("script")
    d["dialogue"] = [
        {"speaker": "AB"[i % 2], "display_name": ("An", "Bình")[i % 2],
         "gender": ("nữ", "nam")[i % 2], "text": "Câu %d. " % i + " ".join(["từ"] * 30)}
        for i in range(6)]
    return d


QUERIES = {"opening": "hand holding phone night", "context": "rainy window",
           "escalation": "empty dining table", "turn": "hospital corridor",
           "ending": "car headlights street"}


class TestQueryValidation(unittest.TestCase):
    def test_valid_phrases(self):
        for q in QUERIES.values():
            self.assertEqual(clean_bg_query(q), q)
        self.assertEqual(clean_bg_query(" Rainy Window. "), "rainy window")

    def test_length_bounds(self):
        self.assertIsNone(clean_bg_query("window"))
        self.assertIsNone(clean_bg_query("one two three four five six"))
        self.assertEqual(clean_bg_query("one two three four five"),
                         "one two three four five")

    def test_non_english_or_non_string(self):
        self.assertIsNone(clean_bg_query("cửa sổ mưa"))
        self.assertIsNone(clean_bg_query(None))
        self.assertIsNone(clean_bg_query(["rainy window"]))
        self.assertIsNone(clean_bg_query("rainy window 4k"))

    def test_face_portrait_and_camera_rejected(self):
        for bad in ("woman face closeup", "portrait of sad woman",
                    "man looking at camera", "close-up crying eyes",
                    "smiling selfie", "headshot office", "people staring"):
            self.assertIsNone(clean_bg_query(bad), bad)

    def test_extract_and_scene_mapping(self):
        raw = dict(QUERIES, turn="sad woman portrait", ending="x")
        self.assertEqual(set(extract_bg_queries({"bg_queries": raw})),
                         {"opening", "context", "escalation"})
        qs = scene_queries(DRAMA_SHORTS_TEMPLATE["scenes"], QUERIES)
        self.assertEqual(qs, [QUERIES["opening"], QUERIES["context"],
                              QUERIES["escalation"], QUERIES["turn"],
                              QUERIES["ending"]])
        self.assertEqual(scene_queries(DRAMA_SHORTS_TEMPLATE["scenes"], None),
                         [None] * 5)


class TestWriterBgQueries(unittest.TestCase):
    def test_queries_attached_per_beat(self):
        d = _draft()
        d["bg_queries"] = dict(QUERIES, turn="smiling woman portrait")
        out = w3.normalize_draft(d)
        self.assertEqual(out["bg_queries"], {k: v for k, v in QUERIES.items()
                                             if k != "turn"})

    def test_legacy_payload_without_queries_is_valid(self):
        out = w3.normalize_draft(_draft())
        self.assertNotIn("bg_queries", out)

    def test_garbage_metadata_does_not_invalidate(self):
        d = _draft()
        d["bg_queries"] = "rainy window"
        self.assertNotIn("bg_queries", w3.normalize_draft(d))

    def test_flag_off_keeps_original_v4_prompt(self):
        story = {"id": 1, "raw_content": "x", "metadata": {}}
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", False):
            for fmt in ("narrative", "conversation", "debate"):
                self.assertNotIn("bg_queries", w3.build_prompt(story, "", fmt))

    def test_flag_on_uses_clip_query_prompt(self):
        story = {"id": 1, "raw_content": "x", "metadata": {}}
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", True):
            for fmt in ("narrative", "conversation", "debate"):
                self.assertIn("bg_queries", w3.build_prompt(story, "", fmt))

    def test_dialogue_formats_keep_queries(self):
        d = _dlg_draft()
        d["bg_queries"] = QUERIES
        out = w3.normalize_draft(d, "conversation")
        self.assertEqual(out["bg_queries"], QUERIES)


def _fake_video(vid, w=1080, h=1920):
    return {"id": vid, "video_files": [
        {"width": w, "height": h, "quality": "hd", "link": f"http://x/{vid}.mp4"}]}


class TestFindSceneClip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (patch.object(pd, "DRAMA_CLIP_CACHE_DIR", self.tmp),
                  patch.object(config, "PEXELS_API_KEY", "k"),
                  patch.object(pd, "_last_pexels_error", None)):
            p.start()
            self.addCleanup(p.stop)
        self.downloads = []

        def fake_download(url, out, **kw):
            self.downloads.append(url)
            with open(out, "wb") as f:
                f.write(b"x")
            return True
        p = patch.object(pd, "_download_file", side_effect=fake_download)
        p.start()
        self.addCleanup(p.stop)

    def test_uniqueness_downloads_and_cache(self):
        state = {"downloads": 0, "max_downloads": 5}
        used = set()
        with patch.object(pd, "_search_videos",
                          return_value=[_fake_video(1), _fake_video(2)]) as s:
            a = pd.find_scene_clip("rainy window", used, state)
            b = pd.find_scene_clip("rainy window", used, state)
            c = pd.find_scene_clip("rainy window", used, state)
        self.assertNotEqual(a, b)
        self.assertIsNone(c)  # both ids already used in this video
        self.assertEqual(used, {1, 2})
        self.assertEqual(s.call_args.args[0], "rainy window")
        self.assertEqual(state["downloads"], 2)
        # new video: cached files are reused with no new download
        n = len(self.downloads)
        with patch.object(pd, "_search_videos", return_value=[_fake_video(1)]):
            again = pd.find_scene_clip("rainy window", set(), {"downloads": 0})
        self.assertEqual(again, a)
        self.assertEqual(len(self.downloads), n)

    def test_recent_clips_avoided_across_videos(self):
        with patch.object(pd, "_search_videos",
                          return_value=[_fake_video(1), _fake_video(2)]):
            first = pd.find_scene_clip("q q", set(), {"downloads": 0})
            second = pd.find_scene_clip("q q", set(), {"downloads": 0})
        self.assertNotEqual(first, second)

    def test_download_ceiling_is_hard(self):
        state = {"downloads": 0, "max_downloads": 2}
        used = set()
        vids = [_fake_video(i) for i in range(1, 8)]
        with patch.object(pd, "_search_videos", return_value=vids):
            got = [pd.find_scene_clip("q q", used, state) for _ in range(5)]
        self.assertEqual(len([g for g in got if g]), 2)
        self.assertEqual(len(self.downloads), 2)

    def test_provider_rejection_blocks_later_calls(self):
        state = {"downloads": 0}

        def reject(*a, **k):
            pd._last_pexels_error = "auth"
            return []
        with patch.object(pd, "_search_videos", side_effect=reject) as s:
            self.assertIsNone(pd.find_scene_clip("q q", set(), state))
            self.assertIsNone(pd.find_scene_clip("q q", set(), state))
        self.assertEqual(s.call_count, 1)
        self.assertTrue(state["blocked"])

    def test_spent_deadline_blocks_search_and_download(self):
        state = {"downloads": 0, "remaining": lambda: 0.0}
        with patch.object(pd, "_search_videos", return_value=[_fake_video(1)]) as s:
            self.assertIsNone(pd.find_scene_clip("q q", set(), state))
        s.assert_not_called()
        self.assertEqual(self.downloads, [])

    def test_deadline_expiring_after_search_skips_download(self):
        left = iter([50.0, 50.0, 0.0, 0.0])
        state = {"downloads": 0, "remaining": lambda: next(left)}
        with patch.object(pd, "_search_videos", return_value=[_fake_video(1)]):
            self.assertIsNone(pd.find_scene_clip("q q", set(), state))
        self.assertEqual(self.downloads, [])

    def test_remaining_budget_passed_to_download(self):
        seen = []

        def fake(url, out, **kw):
            seen.append(kw)
            with open(out, "wb") as f:
                f.write(b"x")
            return True
        state = {"downloads": 0, "remaining": lambda: 40.0}
        with patch.object(pd, "_search_videos", return_value=[_fake_video(1)]), \
                patch.object(pd, "_download_file", side_effect=fake):
            self.assertIsNotNone(pd.find_scene_clip("q q", set(), state))
        self.assertIs(seen[0]["remaining"], state["remaining"])

    def test_no_matches_and_failed_download(self):
        with patch.object(pd, "_search_videos", return_value=[]):
            self.assertIsNone(pd.find_scene_clip("q q", set(), {}))
        with patch.object(pd, "_search_videos", return_value=[_fake_video(9)]), \
                patch.object(pd, "_download_file", return_value=False):
            self.assertIsNone(pd.find_scene_clip("q q", set(), {}))


class TestClipSegmentCommand(unittest.TestCase):
    def test_clip_command_fills_frame_darkens_and_drops_audio(self):
        cmd = build_scene_segment_command(
            "clip.mp4", False, 6.0, 1080, 1920, "out.mp4",
            overlay_png="lt.png", darken=True, is_video=True)
        s = " ".join(cmd)
        self.assertIn("-an", cmd)
        self.assertIn("-stream_loop -1 -i clip.mp4", s)
        self.assertIn("crop=", s)  # fill, no bars
        self.assertNotIn("pad=", s)
        self.assertIn("eq=brightness", s)
        # overlays are composited after the darkened background
        self.assertLess(s.index("eq=brightness"), s.index("overlay="))
        self.assertEqual(cmd[cmd.index("-t") + 1], "6.0")

    def test_photo_command_unchanged_without_flag(self):
        cmd = build_scene_segment_command("a.png", False, 3.0, 1080, 1920, "o.mp4")
        self.assertNotIn("-an", cmd)


class TestReelClipMode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.commands = []

        self.timeouts = []

        def run(cmd, out, **kw):
            self.commands.append(cmd)
            self.timeouts.append(kw.get("timeout"))
            return out
        for p in (patch.object(dc, "_run_ffmpeg", side_effect=run),
                  patch.object(dc, "_resolve_scene_background",
                               return_value=("color=c=0x000000:s=1080x1920", True))):
            self.photo_resolver = p.start()
            self.addCleanup(p.stop)
        self.queries = list(QUERIES.values())
        self.seen = []

    def _finder(self, outage=None):
        def find(query, used, state):
            self.seen.append(query)
            if outage and query in outage:
                return None
            used.add(query)
            return "/clips/" + query.replace(" ", "_") + ".mp4"
        return find

    def _reel(self, **kw):
        kw.setdefault("clip_finder", self._finder())
        kw.setdefault("probe_duration", lambda p: 60.0)
        return build_drama_scene_reel(DRAMA_SHORTS_TEMPLATE, 82.0, 1080, 1920,
                                      self.tmp, scene_queries=self.queries, **kw)

    def _segment_inputs(self):
        return [c[c.index("-i") + 1] for c in self.commands
                if "scene_reel.mp4" not in c[-1]]

    def test_each_scene_uses_its_own_query_and_clip(self):
        self.assertIsNotNone(self._reel())
        self.assertEqual(self.seen, self.queries)
        inputs = self._segment_inputs()
        self.assertEqual(len(set(inputs)), 5)
        self.assertTrue(all(i.endswith(".mp4") and "/clips/" in i for i in inputs))
        self.photo_resolver.assert_not_called()

    def test_total_outage_falls_back_to_photos(self):
        reel = self._reel(clip_finder=lambda q, u, s: None)
        self.assertIsNotNone(reel)
        self.assertEqual(self.photo_resolver.call_count, 5)

    def test_mixed_outcomes_keep_working_scenes(self):
        outage = {self.queries[1], self.queries[3]}
        reel = self._reel(clip_finder=self._finder(outage))
        self.assertIsNotNone(reel)
        self.assertEqual(self.photo_resolver.call_count, 2)
        self.assertEqual(len([i for i in self._segment_inputs() if "/clips/" in i]), 3)

    def test_invalid_or_missing_phrase_uses_photo_without_search(self):
        self.queries = [None, self.queries[1], None, self.queries[3], self.queries[4]]
        self.assertIsNotNone(self._reel())
        self.assertEqual(self.seen, [self.queries[1], self.queries[3], self.queries[4]])
        self.assertEqual(self.photo_resolver.call_count, 2)

    def test_short_unloopable_clip_falls_back(self):
        self._reel(probe_duration=lambda p: 1.0)
        self.assertEqual(self.photo_resolver.call_count, 5)

    def test_short_loopable_clip_is_looped(self):
        self._reel(probe_duration=lambda p: 3.0)
        self.photo_resolver.assert_not_called()
        self.assertTrue(all("-stream_loop" in c for c in self.commands[:5]))

    def test_unprobeable_clip_falls_back(self):
        self._reel(probe_duration=lambda p: 0.0)
        self.assertEqual(self.photo_resolver.call_count, 5)

    def test_clip_render_error_falls_back_to_photo(self):
        def run(cmd, out, **kw):
            self.commands.append(cmd)
            return None if "-an" in cmd else out
        with patch.object(dc, "_run_ffmpeg", side_effect=run):
            self.assertIsNotNone(self._reel())
        self.assertEqual(self.photo_resolver.call_count, 5)

    def test_finder_exception_never_breaks_video(self):
        def boom(q, u, s):
            raise RuntimeError("network")
        self.assertIsNotNone(self._reel(clip_finder=boom))
        self.assertEqual(self.photo_resolver.call_count, 5)

    def test_time_budget_bounds_extra_work(self):
        now = [0.0]
        base = self._finder()

        def slow_find(q, u, s):  # a lookup that burns the whole 90 s budget
            now[0] += 100
            return base(q, u, s)
        reel = self._reel(clock=lambda: now[0], clip_finder=slow_find)
        self.assertIsNotNone(reel)
        # lookup finished after the deadline: that scene and all later ones use photos
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.photo_resolver.call_count, 5)
        self.assertTrue(all("-an" not in c for c in self.commands))

    def test_render_gets_remaining_budget_as_timeout(self):
        now = [0.0]
        base = self._finder()

        def find(q, u, s):
            now[0] += 30
            return base(q, u, s)
        self._reel(clock=lambda: now[0], clip_finder=find)
        # scene 0: 90 - 30 = 60 s left for its ffmpeg run
        self.assertEqual(self.timeouts[0], 60.0)
        self.assertTrue(all(t <= 90 for t in self.timeouts[:2]))

    def test_finder_state_exposes_shared_deadline(self):
        states = []

        def find(q, u, s):
            states.append(s)
            return None
        self._reel(clip_finder=find, clock=lambda: 10.0)
        self.assertEqual(states[0]["remaining"](), config_drama.DRAMA_BG_VIDEO_TIME_BUDGET_SECONDS)

    def test_switch_off_makes_no_stock_calls(self):
        with patch("video.pexels_downloader.find_scene_clip") as f:
            reel = build_drama_scene_reel(DRAMA_SHORTS_TEMPLATE, 82.0, 1080,
                                          1920, self.tmp)
        self.assertIsNotNone(reel)
        f.assert_not_called()
        self.assertEqual(self.photo_resolver.call_count, 5)
        self.assertTrue(all("-an" not in c for c in self.commands))


class TestExperimentArm(unittest.TestCase):
    def setUp(self):
        import main_drama
        self.md = main_drama

    def test_off_means_no_enrollment(self):
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", False):
            self.assertIsNone(self.md.bg_experiment_arm(datetime(2026, 7, 2)))

    def test_default_is_off(self):
        self.assertFalse(config_drama.DRAMA_BG_VIDEO_ENABLED)

    def test_even_day_clip_odd_day_photo(self):
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", True):
            self.assertEqual(self.md.bg_experiment_arm(datetime(2026, 7, 2)), "clip")
            self.assertEqual(self.md.bg_experiment_arm(datetime(2026, 7, 3)), "photo")

    def test_injected_clock_used(self):
        with patch.object(config_drama, "DRAMA_BG_VIDEO_ENABLED", True), \
                patch.object(self.md, "_bg_now", return_value=datetime(2026, 7, 30)):
            self.assertEqual(self.md.bg_experiment_arm(), "clip")


if __name__ == "__main__":
    unittest.main()
