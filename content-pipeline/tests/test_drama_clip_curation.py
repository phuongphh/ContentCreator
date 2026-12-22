from __future__ import annotations

"""Drama clip curation (look at stills, hard-reject flags, multi-clip scenes,
fallbacks, report) — all offline: stock search, Haiku and ffmpeg are faked."""

import base64
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config
import config_drama
from analytics.pricing import cost_usd
import processors.drama_clip_curator as cc
from processors.drama_bg_queries import (
    extract_bg_queries, scene_contexts, scene_queries, scene_query_sets,
)
import video.pexels_downloader as pd
from video import drama_composer as dc
from video.drama_composer import build_drama_scene_reel
from video.templates.drama import DRAMA_SHORTS_TEMPLATE

try:
    from PIL import Image
except ImportError:  # optional in the bare unit-test environment
    Image = None

SCENES = DRAMA_SHORTS_TEMPLATE["scenes"]
THREE = ["empty dining table", "beer bar neon", "warm lamp light"]


def _cand(cid, duration=10.0, frames=3):
    return {"id": cid, "name": f"pexels_{cid}_portrait.mp4", "duration": duration,
            "frames": [f"http://img/{cid}_{k}.jpg" for k in range(frames)],
            "video": {"id": cid}}


def _row(cid, score=8, face=False, cam=False, mood=False, reason="ok"):
    return {"id": cid, "score": score, "face_visible": face,
            "smiling_or_looking_at_camera": cam, "mood_conflict": mood,
            "reason": reason}


class FakeWorld:
    """Fake stock provider + scorer + downloader for one ClipCurator."""

    def __init__(self, cands, rows=None, lengths=None, reply=None):
        self.cands = cands
        self.rows = rows if rows is not None else [_row(c["id"]) for c in cands]
        self.lengths = lengths or {}
        self.reply = reply
        self.searches = []
        self.score_calls = []
        self.downloads = []

    def searcher(self, queries, used, state, limit=12, frames=3):
        self.searches.append((list(queries), limit, frames))
        return [c for c in self.cands if c["id"] not in used]

    def scorer(self, cands, context, queries, timeout):
        self.score_calls.append({"ids": [c["id"] for c in cands], "context": context,
                                 "queries": queries, "frames": [c["frames"] for c in cands]})
        if isinstance(self.reply, Exception):
            raise self.reply
        text = self.reply if self.reply is not None else json.dumps({"clips": self.rows})
        return text, 0.002

    def downloader(self, cand, state):
        self.downloads.append(cand["id"])
        return f"/clips/{cand['id']}.mp4"

    def probe(self, path):
        cid = int(os.path.basename(path).split(".")[0])
        return self.lengths.get(cid, 10.0)

    def curator(self, state=None, **kw):
        return cc.ClipCurator(state if state is not None else {"remaining": lambda: 90.0},
                              searcher=self.searcher, scorer=self.scorer,
                              downloader=self.downloader, probe=self.probe,
                              recent=lambda: set(), **kw)


class TestQuerySets(unittest.TestCase):
    def test_three_one_and_zero_phrases(self):
        three = {"opening": THREE, "context": "rainy window"}
        sets = scene_query_sets(SCENES, three)
        self.assertEqual(sets[0], THREE)
        self.assertEqual(sets[1], ["rainy window"])  # legacy single phrase
        self.assertEqual(sets[2], [])
        self.assertEqual(scene_query_sets(SCENES, None), [[]] * 5)
        self.assertEqual(scene_queries(SCENES, three)[:2], [THREE[0], "rainy window"])

    def test_invalid_and_duplicate_phrases_dropped(self):
        raw = {"opening": ["rainy window", "rainy window", "smiling woman face", "x"]}
        self.assertEqual(extract_bg_queries({"bg_queries": raw}),
                         {"opening": ["rainy window"]})
        self.assertEqual(extract_bg_queries({"bg_queries": {"opening": ["x", 3]}}), {})

    def test_at_most_three_phrases(self):
        raw = {"opening": ["a b", "c d", "e f", "g h"]}
        self.assertEqual(len(extract_bg_queries({"bg_queries": raw})["opening"]), 3)

    def test_scene_contexts(self):
        beats = {"opening": "mở", "escalation": ["một", "hai"]}
        ctx = scene_contexts(SCENES, beats)
        self.assertEqual(ctx[0], "mở")
        self.assertEqual(ctx[2], "một hai")
        self.assertEqual(ctx[1], "")
        self.assertEqual(scene_contexts(SCENES, None), [""] * 5)


class TestSearchCandidates(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(config, "PEXELS_API_KEY", "k"),
                  patch.object(pd, "_last_pexels_error", None)):
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _video(vid, n_pics=6):
        return {"id": vid, "duration": 8,
                "video_pictures": [{"picture": f"http://p/{vid}_{k}.jpg"} for k in range(n_pics)]}

    def test_dedup_across_queries_cap_and_spaced_frames(self):
        by_query = {THREE[0]: [self._video(i) for i in range(1, 7)],
                    THREE[1]: [self._video(i) for i in range(4, 10)],
                    THREE[2]: [self._video(i) for i in range(10, 16)]}
        with patch.object(pd, "_search_videos",
                          side_effect=lambda q, **k: by_query[q]):
            out = pd.search_scene_candidates(THREE, {2}, {}, limit=12, frames=3)
        ids = [c["id"] for c in out]
        self.assertEqual(len(ids), 12)
        self.assertEqual(len(set(ids)), 12)
        self.assertNotIn(2, ids)  # used in this video
        self.assertEqual(out[0]["frames"], ["http://p/1_0.jpg", "http://p/1_2.jpg",
                                            "http://p/1_5.jpg"])
        self.assertEqual(out[0]["duration"], 8.0)

    def test_provider_rejection_blocks(self):
        state = {}

        def reject(*a, **k):
            pd._last_pexels_error = "auth"
            return []
        with patch.object(pd, "_search_videos", side_effect=reject):
            self.assertEqual(pd.search_scene_candidates(THREE, set(), state), [])
        self.assertTrue(state["blocked"])

    def test_search_exception_is_swallowed(self):
        with patch.object(pd, "_search_videos", side_effect=RuntimeError("down")):
            self.assertEqual(pd.search_scene_candidates(THREE, set(), {}), [])

    def test_no_phrase_no_key_or_spent_deadline_means_no_search(self):
        with patch.object(pd, "_search_videos") as s:
            self.assertEqual(pd.search_scene_candidates([], set(), {}), [])
            self.assertEqual(pd.search_scene_candidates(
                THREE, set(), {"remaining": lambda: 0.0}), [])
            with patch.object(config, "PEXELS_API_KEY", ""):
                self.assertEqual(pd.search_scene_candidates(THREE, set(), {}), [])
        s.assert_not_called()


class TestParseAndFlags(unittest.TestCase):
    def test_each_flag_rejects_a_high_score(self):
        for flag in ("face", "cam", "mood"):
            reply = json.dumps({"clips": [_row(1, score=10, **{flag: True})]})
            v = cc.parse_verdicts(reply, [1])
            self.assertEqual(v[1]["score"], 10.0)
            self.assertFalse(cc.is_eligible(v[1], 6), flag)

    def test_flags_are_independent_and_clean_clip_passes(self):
        v = cc.parse_verdicts(json.dumps({"clips": [_row(1, face=True, cam=True)]}), [1])
        self.assertEqual(v[1]["flags"], {"face_visible": True,
                                         "smiling_or_looking_at_camera": True,
                                         "mood_conflict": False})
        ok = cc.parse_verdicts(json.dumps({"clips": [_row(1, score=7)]}), [1])
        self.assertTrue(cc.is_eligible(ok[1], 6))
        self.assertFalse(cc.is_eligible(ok[1], 8))

    def test_dark_clip_is_not_rejected(self):
        reply = json.dumps({"clips": [_row(1, score=9, reason="very dark but fits")]})
        self.assertTrue(cc.is_eligible(cc.parse_verdicts(reply, [1])[1], 6))
        self.assertNotIn("dark", cc.build_prompt("x", ["q q"]).split("Với MỖI")[1])

    def test_malformed_rows_are_dropped(self):
        bad_rows = [
            {"id": 1, "score": 9, "face_visible": False},  # flags missing
            {"id": 2, "score": "9", "face_visible": False,
             "smiling_or_looking_at_camera": False, "mood_conflict": False},
            {"id": 3, "score": 11, "face_visible": False,
             "smiling_or_looking_at_camera": False, "mood_conflict": False},
            {"id": 4, "score": 9, "face_visible": "maybe",
             "smiling_or_looking_at_camera": False, "mood_conflict": False},
            {"id": 99, **_row(99)},  # unknown id
            "junk",
        ]
        self.assertEqual(cc.parse_verdicts(json.dumps({"clips": bad_rows}), [1, 2, 3, 4]), {})
        for text in ("", "not json", "{broken", json.dumps([1, 2]), '{"clips": 5}'):
            self.assertEqual(cc.parse_verdicts(text, [1]), {})

    def test_yes_no_strings_accepted(self):
        row = {"id": 1, "score": 7, "face_visible": "no",
               "smiling_or_looking_at_camera": "no", "mood_conflict": "yes"}
        v = cc.parse_verdicts(json.dumps({"clips": [row]}), [1])
        self.assertTrue(v[1]["flags"]["mood_conflict"])


class TestCurateScene(unittest.TestCase):
    def test_scorer_gets_scene_text_and_multiple_stills(self):
        w = FakeWorld([_cand(1), _cand(2)])
        out = w.curator().curate_scene(THREE, "Hai người bạn cãi nhau", 5.0)
        call = w.score_calls[0]
        self.assertEqual(call["context"], "Hai người bạn cãi nhau")
        self.assertEqual(call["queries"], THREE)
        self.assertTrue(all(len(f) == 3 and len(set(f)) == 3 for f in call["frames"]))
        self.assertEqual(w.searches[0][1:], (config_drama.DRAMA_BG_VIDEO_CANDIDATES,
                                            config_drama.DRAMA_BG_VIDEO_FRAMES))
        self.assertIn("Hai người bạn cãi nhau", cc.build_prompt("Hai người bạn cãi nhau", THREE))
        self.assertEqual(len(out["clips"]), 1)

    def test_high_score_with_face_is_rejected_next_best_chosen(self):
        w = FakeWorld([_cand(1), _cand(2)],
                      rows=[_row(1, score=10, face=True), _row(2, score=7)])
        out = w.curator().curate_scene(THREE, "c", 5.0)
        self.assertEqual([c["id"] for c in out["clips"]], [2])
        self.assertEqual(w.downloads, [2])

    def test_no_passing_candidate_means_photo(self):
        w = FakeWorld([_cand(1), _cand(2), _cand(3)],
                      rows=[_row(1, face=True), _row(2, cam=True), _row(3, mood=True)])
        out = w.curator().curate_scene(THREE, "c", 5.0)
        self.assertEqual(out["clips"], [])
        self.assertEqual(w.downloads, [])
        low = FakeWorld([_cand(1)], rows=[_row(1, score=3)])
        self.assertEqual(low.curator().curate_scene(THREE, "c", 5.0)["clips"], [])

    def test_dark_scene_clip_with_good_score_is_kept(self):
        w = FakeWorld([_cand(1)], rows=[_row(1, score=8, reason="dark alley fits")])
        out = w.curator().curate_scene(THREE, "c", 5.0)
        self.assertEqual(out["clips"][0]["reason"], "dark alley fits")

    def test_long_scene_uses_several_different_clips(self):
        w = FakeWorld([_cand(i) for i in (1, 2, 3, 4)],
                      rows=[_row(1, 9), _row(2, 8), _row(3, 7), _row(4, 6)],
                      lengths={1: 4.0, 2: 4.0, 3: 4.0, 4: 4.0})
        out = w.curator().curate_scene(THREE, "c", 10.0)
        self.assertEqual([c["id"] for c in out["clips"]], [1, 2, 3])  # at most 3
        self.assertEqual(out["reason"], "ok")

    def test_short_scene_uses_one_clip(self):
        w = FakeWorld([_cand(1), _cand(2)], lengths={1: 20.0, 2: 20.0})
        out = w.curator().curate_scene(THREE, "c", 8.0)
        self.assertEqual(len(out["clips"]), 1)

    def test_repeat_only_when_passing_clips_run_out(self):
        w = FakeWorld([_cand(1), _cand(2)], rows=[_row(1, 9), _row(2, face=True)],
                      lengths={1: 4.0})
        out = w.curator().curate_scene(THREE, "c", 12.0)
        self.assertEqual([c["id"] for c in out["clips"]], [1])
        self.assertIn("repeats", out["reason"])

    def test_no_reuse_across_scenes_and_overlapping_sources(self):
        w = FakeWorld([_cand(1), _cand(2), _cand(3)], lengths={1: 20.0, 2: 20.0, 3: 20.0})
        cur = w.curator()
        used = []
        for _ in range(3):
            out = cur.curate_scene(THREE, "c", 5.0)
            used += [c["id"] for c in out["clips"]]
        self.assertEqual(sorted(used), [1, 2, 3])
        self.assertEqual(cur.curate_scene(THREE, "c", 5.0)["clips"], [])  # pool exhausted

    def test_recently_used_clips_rank_last(self):
        w = FakeWorld([_cand(1), _cand(2)], rows=[_row(1, 9), _row(2, 7)],
                      lengths={1: 20.0, 2: 20.0})
        cur = w.curator()
        cur.recent = lambda: {"pexels_1_portrait.mp4"}
        out = cur.curate_scene(THREE, "c", 5.0)
        self.assertEqual(out["clips"][0]["id"], 2)

    def test_too_short_clip_skipped_and_download_failure_skipped(self):
        w = FakeWorld([_cand(1), _cand(2), _cand(3)], lengths={1: 1.0, 3: 20.0})
        orig = w.downloader
        w.downloader = lambda c, s: None if c["id"] == 2 else orig(c, s)
        out = w.curator().curate_scene(THREE, "c", 5.0)
        self.assertEqual([c["id"] for c in out["clips"]], [3])

    def test_works_with_one_phrase_and_zero_phrases(self):
        w = FakeWorld([_cand(1)])
        self.assertEqual(len(w.curator().curate_scene(["rainy window"], "c", 5.0)["clips"]), 1)
        none = FakeWorld([_cand(1)])
        self.assertEqual(none.curator().curate_scene([], "c", 5.0)["clips"], [])
        self.assertEqual(none.searches, [])


class TestSafety(unittest.TestCase):
    def test_scorer_exception_means_photo(self):
        w = FakeWorld([_cand(1)], reply=RuntimeError("api down"))
        out = w.curator().curate_scene(THREE, "c", 5.0)
        self.assertEqual(out["clips"], [])
        self.assertEqual(w.downloads, [])

    def test_wrong_format_reply_means_photo(self):
        for reply in ("Sorry, I cannot", '{"clips": "x"}', "[]"):
            w = FakeWorld([_cand(1)], reply=reply)
            self.assertEqual(w.curator().curate_scene(THREE, "c", 5.0)["clips"], [])

    def test_stock_outage_and_search_exception_mean_photo(self):
        w = FakeWorld([])
        self.assertEqual(w.curator().curate_scene(THREE, "c", 5.0)["clips"], [])
        self.assertEqual(w.score_calls, [])
        w2 = FakeWorld([_cand(1)])
        w2.searcher = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stock down"))
        self.assertEqual(w2.curator().curate_scene(THREE, "c", 5.0)["clips"], [])

    def test_blocked_provider_makes_no_calls(self):
        w = FakeWorld([_cand(1)])
        out = w.curator({"blocked": True, "remaining": lambda: 90.0}).curate_scene(
            THREE, "c", 5.0)
        self.assertEqual(out["clips"], [])
        self.assertEqual(w.searches, [])

    def test_spent_clock_sends_no_search_or_scoring(self):
        w = FakeWorld([_cand(1)])
        out = w.curator({"remaining": lambda: 0.0}).curate_scene(THREE, "c", 5.0)
        self.assertEqual(out["clips"], [])
        self.assertEqual(w.searches, [])
        self.assertEqual(w.score_calls, [])

    def test_clock_expiring_after_search_sends_no_scoring(self):
        left = iter([50.0, 0.0, 0.0, 0.0])
        w = FakeWorld([_cand(1)])
        out = w.curator({"remaining": lambda: next(left)}).curate_scene(THREE, "c", 5.0)
        self.assertEqual(out["clips"], [])
        self.assertEqual(w.score_calls, [])

    def test_budget_exhaustion_sends_no_more_scoring_calls(self):
        w = FakeWorld([_cand(i) for i in range(1, 13)], lengths={i: 30.0 for i in range(1, 13)})
        cur = w.curator(budget_usd=0.01)
        for _ in range(5):
            cur.curate_scene(THREE, "c", 5.0)
        self.assertLessEqual(cur.spent, 0.01 + 1e-9)
        calls_before = len(w.score_calls)
        self.assertEqual(cur.curate_scene(THREE, "c", 5.0)["reason"], "scoring budget spent")
        self.assertEqual(len(w.score_calls), calls_before)

    def test_candidates_shrink_to_fit_budget(self):
        w = FakeWorld([_cand(i) for i in range(1, 16)])
        cur = w.curator(budget_usd=estimate_for(6))
        cur.curate_scene(THREE, "c", 5.0)
        self.assertLessEqual(len(w.score_calls[0]["ids"]), 6)

    def test_default_cost_target_is_two_cents(self):
        self.assertEqual(config_drama.DRAMA_BG_VIDEO_SCORING_BUDGET_USD, 0.02)


def estimate_for(n):
    return cc.estimate_cost(n, config_drama.DRAMA_BG_VIDEO_FRAMES) + 1e-9


class TestHaikuScorer(unittest.TestCase):
    def test_request_carries_scene_text_and_all_stills(self):
        captured = {}

        class FakeClient:
            def __init__(self, **kw):
                captured["init"] = kw
                self.messages = SimpleNamespace(create=self.create)

            def create(self, **kw):
                captured["req"] = kw
                return SimpleNamespace(
                    usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
                    content=[SimpleNamespace(type="text", text='{"clips": []}')])
        stills = {1: ["a", "b", "c"], 2: ["d", "e", "f"]}
        with patch("anthropic.Anthropic", FakeClient), \
             patch.object(cc, "load_stills", return_value=stills):
            text, cost = cc.haiku_scorer([_cand(1), _cand(2)], "Cảnh quán bia", THREE, 12.0)
        req = captured["req"]
        self.assertEqual(req["model"], config.HAIKU_MODEL)
        content = req["messages"][0]["content"]
        images = [b for b in content if b["type"] == "image"]
        self.assertEqual(len(images), 6)
        self.assertIn("Cảnh quán bia", content[0]["text"])
        self.assertEqual({b["source"]["type"] for b in images}, {"base64"})
        self.assertAlmostEqual(captured["init"]["timeout"], 12.0, delta=1.0)
        self.assertAlmostEqual(cost, cost_usd(config.HAIKU_MODEL, 1000, 200))
        self.assertEqual(text, '{"clips": []}')
        # Real verdicts run ~100-110 tokens per clip; a tighter ceiling cut 8 of
        # 10 live replies mid-JSON and left those scenes without a clip.
        self.assertGreaterEqual(req["max_tokens"], 2 * 250)


    def test_clip_without_stills_is_not_shown_and_no_stills_means_error(self):
        sent = []

        class FakeClient:
            def __init__(self, **kw):
                self.messages = SimpleNamespace(create=self.create)

            def create(self, **kw):
                sent.append(kw["messages"][0]["content"])
                return SimpleNamespace(usage=None,
                                       content=[SimpleNamespace(type="text", text="{}")])
        with patch("anthropic.Anthropic", FakeClient):
            with patch.object(cc, "load_stills", return_value={2: ["x"]}):
                cc.haiku_scorer([_cand(1), _cand(2)], "c", THREE, 12.0)
            with patch.object(cc, "load_stills", return_value={}), \
                 self.assertRaises(RuntimeError):
                cc.haiku_scorer([_cand(1)], "c", THREE, 12.0)
        self.assertEqual(len(sent), 1)
        texts = [b["text"] for b in sent[0] if b["type"] == "text"]
        self.assertIn("Clip id=2:", texts)
        self.assertNotIn("Clip id=1:", texts)


class TestStillsAndCost(unittest.TestCase):
    def _jpeg(self, size):
        out = io.BytesIO()
        Image.new("RGB", size, "gray").save(out, "JPEG")
        return out.getvalue()

    @unittest.skipUnless(Image, "Pillow not installed")
    def test_large_stills_are_shrunk_below_the_token_estimate(self):
        for size in ((1080, 1920), (2160, 3840), (1920, 1080)):
            raw = base64.b64decode(cc._shrink_still(self._jpeg(size)))
            w, h = Image.open(io.BytesIO(raw)).size
            tokens = -(-w // 28) * -(-h // 28)  # Claude vision: 28x28 px patches
            self.assertLessEqual(tokens, config_drama.DRAMA_BG_VIDEO_TOKENS_PER_IMAGE)

    @unittest.skipUnless(Image, "Pillow not installed")
    def test_failed_stills_are_left_out(self):
        good = self._jpeg((90, 160))

        def fake_open(req, timeout=None):
            if "/1_" in req.full_url:
                raise OSError("gone")
            return io.BytesIO(good)
        with patch.object(cc, "urlopen", side_effect=fake_open):
            stills = cc.load_stills([_cand(1), _cand(2)], 5.0)
        self.assertEqual(list(stills), [2])
        self.assertEqual(len(stills[2]), 3)

    def test_default_budget_scores_every_scene_with_all_candidates(self):
        # A wrong price table once spent the whole budget on the first scene.
        cands = [_cand(i) for i in range(100)]
        w = FakeWorld(cands)

        def scorer(cs, context, queries, timeout):
            w.scorer(cs, context, queries, timeout)
            return (json.dumps({"clips": [_row(c["id"]) for c in cs]}),
                    cc.estimate_cost(len(cs), 3))

        def searcher(queries, used, state, limit=12, frames=3):
            return [c for c in cands if c["id"] not in used][:limit]
        cur = cc.ClipCurator({"remaining": lambda: 90.0}, searcher=searcher, scorer=scorer,
                             downloader=w.downloader, probe=w.probe, recent=lambda: set())
        with patch.object(config, "HAIKU_MODEL", "claude-haiku-5-5"):
            for i in range(len(SCENES)):
                self.assertTrue(cur.curate_scene(THREE, f"c{i}", 5.0)["clips"])
        self.assertEqual([len(c["ids"]) for c in w.score_calls], [12] * len(SCENES))
        self.assertLessEqual(cur.spent, 0.02)


class TestReelCuration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.commands = []

        def run(cmd, out, **kw):
            self.commands.append(cmd)
            return out
        for p in (patch.object(dc, "_run_ffmpeg", side_effect=run),
                  patch.object(dc, "_resolve_scene_background",
                               return_value=("color=c=0x000000:s=1080x1920", True))):
            self.photo = p.start()
            self.addCleanup(p.stop)
        self.sets = [THREE] * 5
        self.contexts = ["c%d" % i for i in range(5)]

    def _reel(self, world, report, **kw):
        return build_drama_scene_reel(
            DRAMA_SHORTS_TEMPLATE, 82.0, 1080, 1920, self.tmp,
            scene_queries=self.sets, scene_contexts=self.contexts, curate_clips=True,
            curator=world.curator(**kw.pop("cur", {})), report=report,
            probe_duration=world.probe, **kw)

    def test_clip_scenes_are_reported_with_clip_score_reason(self):
        world = FakeWorld([_cand(i) for i in range(1, 9)],
                          rows=[_row(i, 5 + i % 4, reason=f"r{i}") for i in range(1, 9)],
                          lengths={i: 60.0 for i in range(1, 9)})
        report = {}
        self.assertIsNotNone(self._reel(world, report))
        self.assertEqual(report["scenes_total"], 5)
        self.assertEqual(report["clip_scenes"], 5)
        first = report["scenes"][0]
        self.assertEqual(first["source"], "clip")
        self.assertEqual(set(first["clips"][0]), {"id", "score", "reason"})
        self.assertEqual(world.score_calls[0]["context"], "c0")
        ids = [c["id"] for s in report["scenes"] for c in s["clips"]]
        self.assertEqual(len(ids), len(set(ids)))  # nothing reused across scenes
        self.photo.assert_not_called()

    def test_long_scene_builds_a_montage_of_different_clips(self):
        world = FakeWorld([_cand(i) for i in range(1, 7)], lengths={i: 6.0 for i in range(1, 7)})
        report = {}
        self._reel(world, report)
        montages = [c for c in self.commands if "concat=n=" in " ".join(c)]
        self.assertTrue(montages)
        self.assertEqual(len([a for a in montages[0] if a == "-i"]),
                         int(" ".join(montages[0]).split("concat=n=")[1].split(":")[0]))
        self.assertGreaterEqual(len(report["scenes"][1]["clips"]), 2)  # 12 s scene, 6 s clips

    def test_all_fallback_reports_zero_clip_scenes_and_video_still_renders(self):
        world = FakeWorld([_cand(1)], rows=[_row(1, face=True)])
        report = {}
        self.assertIsNotNone(self._reel(world, report))
        self.assertEqual(report["clip_scenes"], 0)
        self.assertEqual(report["scenes_total"], 5)
        self.assertTrue(all(s["source"] == "photo" and s["reason"] for s in report["scenes"]))
        self.assertEqual(self.photo.call_count, 5)

    def test_model_error_video_still_completes_with_photos(self):
        world = FakeWorld([_cand(1)], reply=RuntimeError("boom"))
        report = {}
        self.assertIsNotNone(self._reel(world, report))
        self.assertEqual(report["clip_scenes"], 0)
        self.assertEqual(self.photo.call_count, 5)

    def test_mixed_clip_and_photo_scenes(self):
        world = FakeWorld([_cand(1)], lengths={1: 60.0})
        report = {}
        self._reel(world, report)
        self.assertEqual(report["clip_scenes"], 1)
        self.assertEqual(self.photo.call_count, 4)

    def test_scenes_without_phrases_use_photo_without_search(self):
        self.sets = [[], THREE, [], [], []]
        world = FakeWorld([_cand(1)], lengths={1: 60.0})
        report = {}
        self._reel(world, report)
        self.assertEqual(len(world.searches), 1)
        self.assertEqual(report["scenes"][0]["reason"], "no search phrase")

    def test_clip_render_failure_falls_back_and_is_not_counted(self):
        def run(cmd, out, **kw):
            return None if "-an" in cmd else out
        world = FakeWorld([_cand(i) for i in range(1, 9)], lengths={i: 60.0 for i in range(1, 9)})
        report = {}
        with patch.object(dc, "_run_ffmpeg", side_effect=run):
            self.assertIsNotNone(self._reel(world, report))
        self.assertEqual(report["clip_scenes"], 0)

    def test_time_budget_spent_stops_scoring(self):
        now = [0.0]
        world = FakeWorld([_cand(i) for i in range(1, 9)], lengths={i: 60.0 for i in range(1, 9)})
        orig = world.scorer

        def slow(*a, **k):
            now[0] += 100
            return orig(*a, **k)
        world.scorer = slow
        report = {}
        self.assertIsNotNone(build_drama_scene_reel(
            DRAMA_SHORTS_TEMPLATE, 82.0, 1080, 1920, self.tmp, scene_queries=self.sets,
            scene_contexts=self.contexts, curate_clips=True, clock=lambda: now[0],
            curator=cc.ClipCurator({"downloads": 0, "remaining": lambda: 90 - now[0]},
                                   searcher=world.searcher, scorer=world.scorer,
                                   downloader=world.downloader, probe=world.probe,
                                   recent=lambda: set()),
            report=report, probe_duration=world.probe))
        self.assertEqual(len(world.score_calls), 1)
        self.assertEqual(report["clip_scenes"], 0)

    def test_photo_arm_and_legacy_path_never_touch_curation(self):
        with patch.object(cc.ClipCurator, "curate_scene") as cur:
            build_drama_scene_reel(DRAMA_SHORTS_TEMPLATE, 82.0, 1080, 1920, self.tmp)
            build_drama_scene_reel(
                DRAMA_SHORTS_TEMPLATE, 82.0, 1080, 1920, self.tmp,
                scene_queries=["rainy window"] * 5,
                clip_finder=lambda q, u, s: None, probe_duration=lambda p: 5.0)
        cur.assert_not_called()


class TestReportAndCompare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _video(self, name, arm, report=None):
        path = os.path.join(self.tmp, name)
        if report is not None:
            cc.save_report(path, report)
        return {"id": 1, "video_path": path, "experiment_arm": arm}

    def test_save_and_load_roundtrip_with_counts(self):
        path = os.path.join(self.tmp, "v.mp4")
        cc.save_report(path, {"scenes": [{"source": "clip"}, {"source": "photo"}]})
        rep = cc.load_report(path)
        self.assertEqual((rep["scenes_total"], rep["clip_scenes"]), (2, 1))
        self.assertIsNone(cc.load_report(os.path.join(self.tmp, "none.mp4")))
        self.assertIsNone(cc.load_report(None))

    def test_compare_distinguishes_clip_arm_that_came_out_all_photo(self):
        from analytics import experiment_compare as ec
        videos = [
            self._video("a.mp4", "clip", {"scenes": [{"source": "clip"}, {"source": "photo"}]}),
            self._video("b.mp4", "clip", {"scenes": [{"source": "photo"}] * 5}),
            self._video("c.mp4", "clip"),  # no report yet
            self._video("d.mp4", "photo"),
        ]
        with patch.object(ec, "get_videos_by_experiment", return_value=videos):
            usage = ec.clip_usage_summary("drama_bg_video")
            self.assertEqual(usage, {"assigned_clip": 3, "with_clips": 1, "all_photo": 1,
                                     "unknown": 1, "clip_scenes": 1, "scenes": 7})
            self.assertIsNone(ec.clip_usage_summary("other_experiment"))
            text = ec.format_comparison({"experiment_id": "drama_bg_video", "metric": "views",
                                         "arms": {}, "clip_usage": usage})
        self.assertIn("toàn ảnh", text)
        self.assertIn("1 video xếp nhóm clip nhưng ra toàn ảnh", text)

    def test_other_experiments_report_unchanged(self):
        from analytics import experiment_compare as ec
        with patch.object(ec, "get_videos_by_experiment", return_value=[]), \
                patch.object(ec.video_metrics, "latest_per_video", return_value=[]):
            res = ec.compare_arms("thumb_style")
        self.assertIsNone(res["clip_usage"])
        self.assertNotIn("Nhóm clip", ec.format_comparison(
            dict(res, arms={}, note="n")))


class TestComposeFallbackReport(unittest.TestCase):
    def test_failed_reel_clears_clip_claims(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        audio = os.path.join(tmp, "a.mp3")
        open(audio, "wb").close()
        report = {"scenes": [{"source": "clip"}]}
        with patch("video.tts_client.get_audio_duration", return_value=30.0), \
                patch.object(dc, "build_drama_scene_reel", return_value=None), \
                patch.object(dc, "compose_video", return_value="out.mp4"), \
                patch.object(config, "ENABLE_BGM", False):
            dc.compose_drama_video(audio, None, os.path.join(tmp, "o.mp4"),
                                   scene_queries=[THREE] * 5, curate_clips=True,
                                   bg_report=report)
        self.assertEqual(report["scenes"], [])
        self.assertTrue(report["reel_failed"])


if __name__ == "__main__":
    unittest.main()
