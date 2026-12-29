"""Tests for main_drama.py (Phase 5 — Drama orchestrator)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import storage.database as db
import storage.migrate as migrate
import main_drama


def _dialogue(n=4):
    return [{"speaker": "AB"[i % 2], "display_name": ("Lan", "Minh")[i % 2],
             "text": f"câu {i}"} for i in range(n)]


class TestV3ClosingQuestion(unittest.TestCase):
    """The take-a-side question of a v3 dialogue script is the narrator's line."""

    Q = "Bạn chọn phe con dâu hay mẹ chồng?"

    def setUp(self):
        cta = patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", "")
        cta.start()
        self.addCleanup(cta.stop)

    def test_question_is_a_narrator_turn_after_the_last_line(self):
        dialogue = _dialogue()
        narration = main_drama.build_narration(
            {"v3": True, "question": {"text": self.Q}}, dialogue)
        self.assertEqual([t["speaker"] for t in dialogue], ["A", "B", "A", "B", "N"])
        self.assertEqual(dialogue[-1]["text"], self.Q)
        self.assertEqual(dialogue[-2]["text"], "câu 3")
        self.assertTrue(narration.endswith(self.Q))
        self.assertEqual(narration.count(self.Q), 1)

    def test_question_glued_to_last_line_moves_to_narrator(self):
        dialogue = _dialogue()
        dialogue[-1]["text"] += " " + self.Q
        narration = main_drama.build_narration(
            {"v3": True, "question": {"text": self.Q}}, dialogue)
        self.assertEqual(dialogue[-2]["text"], "câu 3")
        self.assertEqual(dialogue[-1], {"speaker": "N", "display_name": "", "text": self.Q})
        self.assertEqual(narration.count(self.Q), 1)

    def test_markup_in_question_is_cleaned_and_still_matched(self):
        from processors.drama_rewriter import parse_dialogue
        raw_q = "Bạn chọn **Lan** hay Minh?"
        raw = _dialogue()
        raw[-1]["text"] += " " + raw_q
        dialogue = parse_dialogue({"dialogue": raw})
        narration = main_drama.build_narration(
            {"v3": True, "question": {"text": raw_q}}, dialogue)
        self.assertNotIn("*", narration)
        self.assertEqual(dialogue[-1]["text"], "Bạn chọn Lan hay Minh?")
        self.assertEqual(dialogue[-2]["text"], "câu 3")
        self.assertEqual(narration.count("Bạn chọn Lan hay Minh?"), 1)

    def test_old_writer_dialogue_gets_no_question(self):
        dialogue = _dialogue()
        narration = main_drama.build_narration({"question": {"text": self.Q}}, dialogue)
        self.assertNotIn(self.Q, narration)
        self.assertEqual(len(dialogue), 4)


class TestBuildNarration(unittest.TestCase):
    def setUp(self):
        # The subscribe-CTA guarantee is tested separately (TestNarrationCta);
        # blank it here so the dedupe/ordering assertions stay byte-exact.
        self._cta = patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", "")
        self._cta.start()
        self.addCleanup(self._cta.stop)

    def test_joins_hook_script_commentary(self):
        rewrite = {"hook": "Hook sốc!", "script": "Chuyện là thế này...",
                   "vn_commentary": "Ở Việt Nam mình..."}
        narration = main_drama.build_narration(rewrite)
        self.assertEqual(
            narration,
            "Hook sốc!\n\nChuyện là thế này...\n\nỞ Việt Nam mình...")

    def test_no_duplicate_when_script_contains_hook(self):
        rewrite = {"hook": "Hook sốc!",
                   "script": "Hook sốc! Chuyện là thế này...",
                   "vn_commentary": "Bình luận."}
        narration = main_drama.build_narration(rewrite)
        self.assertEqual(narration.count("Hook sốc!"), 1)

    def test_dialogue_formats_preserve_spoken_turns_without_reading_metadata(self):
        script = (
            'Chị Mai hỏi: "Sao anh tự ý cho vay khoản tiết kiệm của nhà mình?" '
            'Anh Tuấn đáp: "Em trai đang gặp khó khăn, anh muốn giúp nó." '
            'Chị Mai phản biện: "Nhưng tiền đóng học của con thì sao?" '
            'Anh Tuấn nói: "Anh nghĩ tháng sau em sẽ trả." '
            'Chị Mai hỏi tiếp: "Nếu không trả đúng hẹn, ai lo cho con?" '
            'Anh Tuấn im lặng rồi đáp: "Anh nên bàn với em trước."'
        )
        for narrative_format in ("conversation", "debate"):
            with self.subTest(narrative_format=narrative_format):
                narration = main_drama.build_narration({
                    "hook": "Một khoản tiền làm cả nhà bất hòa.",
                    "script": script,
                    "vn_commentary": "Giúp người thân cũng cần thống nhất trong gia đình.",
                    "narrative_format": narrative_format,
                    "narrative_sequence": 10,
                })
                self.assertIn(script, narration)
                self.assertNotIn(narrative_format, narration)
                self.assertNotIn("narrative_sequence", narration)

    def test_no_duplicate_commentary(self):
        rewrite = {"hook": "H", "script": "Chuyện. Bình luận góc nhìn Việt.",
                   "vn_commentary": "Bình luận góc nhìn Việt."}
        narration = main_drama.build_narration(rewrite)
        self.assertEqual(narration.count("Bình luận góc nhìn Việt."), 1)

    def test_empty_rewrite(self):
        self.assertEqual(main_drama.build_narration({}), "")

    def test_reactions_placed_between_script_and_commentary(self):
        rewrite = {"hook": "Hook!", "script": "Câu chuyện chính.",
                   "vn_reactions": "Cư dân mạng phán bên kia quá đáng thật.",
                   "vn_commentary": "Góc nhìn của mình là..."}
        narration = main_drama.build_narration(rewrite)
        self.assertEqual(
            narration,
            "Hook!\n\nCâu chuyện chính.\n\n"
            "Cư dân mạng phán bên kia quá đáng thật.\n\nGóc nhìn của mình là...")

    def test_missing_reactions_is_backward_compatible(self):
        # Stories with no comments have no vn_reactions -> narration unchanged.
        rewrite = {"hook": "Hook!", "script": "Câu chuyện.",
                   "vn_commentary": "Bình luận."}
        self.assertEqual(main_drama.build_narration(rewrite),
                         "Hook!\n\nCâu chuyện.\n\nBình luận.")

    def test_empty_reactions_skipped(self):
        rewrite = {"hook": "H", "script": "S", "vn_reactions": "",
                   "vn_commentary": "C"}
        self.assertEqual(main_drama.build_narration(rewrite), "H\n\nS\n\nC")

    def test_hook_repeated_with_different_punctuation_not_duplicated(self):
        # The "title read twice" bug: the model restates the hook as the
        # script's opening line with only punctuation/case differences, which
        # a raw substring check missed.
        rewrite = {"hook": "Tôi không ngờ chồng mình lại làm vậy!",
                   "script": ("Tôi không ngờ, chồng mình lại làm vậy. "
                              "Chuyện bắt đầu từ một buổi tối..."),
                   "vn_commentary": "Bình luận dài về góc nhìn Việt."}
        narration = main_drama.build_narration(rewrite)
        self.assertEqual(narration.lower().count("không ngờ"), 1)
        self.assertTrue(narration.startswith("Tôi không ngờ, chồng mình"))

    def test_hook_paraphrased_at_script_start_not_duplicated(self):
        # Fuzzy prefix match: a few words shifted, still the same spoken line.
        rewrite = {"hook": "Tôi không ngờ chồng mình lại đối xử như vậy",
                   "script": ("Không ngờ chồng mình lại đối xử như vậy. "
                              "Hôm đó tôi đi làm về sớm hơn thường lệ...")}
        narration = main_drama.build_narration(rewrite)
        self.assertTrue(narration.startswith("Không ngờ chồng mình"))

    def test_exact_repeat_mid_script_not_duplicated(self):
        # Normalized containment scans the whole script, not just its opening —
        # a hook restated verbatim mid-story is still a spoken duplicate.
        rewrite = {"hook": "Mẹ chồng tôi đã nói dối suốt ba năm",
                   "script": ("Chuyện bắt đầu từ ngày cưới. "
                              "Sau này tôi mới biết mẹ chồng tôi đã nói dối "
                              "suốt ba năm, nhưng lúc đó tôi không hề hay.")}
        narration = main_drama.build_narration(rewrite)
        self.assertEqual(narration.lower().count("nói dối suốt ba năm"), 1)

    def test_unrelated_short_hook_kept(self):
        # A genuinely distinct hook must never be fuzzy-matched away.
        rewrite = {"hook": "Cả nhà tôi sốc nặng!",
                   "script": "Hôm đó là một ngày bình thường như mọi ngày khác."}
        narration = main_drama.build_narration(rewrite)
        self.assertTrue(narration.startswith("Cả nhà tôi sốc nặng!"))


class TestNarrationCta(unittest.TestCase):
    """Owner request 07/2026: drama narration ends with a follow-style CTA."""

    CTA = "Follow để nghe chuyện đời mỗi ngày nhé!"

    def test_cta_appended_when_missing(self):
        rewrite = {"hook": "Hook!", "script": "Câu chuyện.",
                   "vn_commentary": "Góc nhìn của mình là vậy đó."}
        with patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", self.CTA):
            narration = main_drama.build_narration(rewrite)
        self.assertTrue(narration.endswith(self.CTA))

    def test_cta_not_duplicated_when_commentary_already_follows(self):
        # The drama CTA is follow-flavored — a commentary that already ends
        # with a "follow" call must not get a second CTA appended.
        rewrite = {"hook": "Hook!", "script": "Câu chuyện.",
                   "vn_commentary": ("Còn bạn thì sao? Follow để nghe chuyện "
                                     "đời mỗi ngày nhé!")}
        with patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", self.CTA):
            narration = main_drama.build_narration(rewrite)
        self.assertEqual(narration.lower().count("follow"), 1)

    def test_cta_not_duplicated_when_commentary_says_subscribe(self):
        # Old stories rewritten before the prompt change may say "đăng ký
        # kênh" — that still counts as a CTA.
        rewrite = {"hook": "Hook!", "script": "Câu chuyện.",
                   "vn_commentary": ("Còn bạn thì sao? Đăng ký kênh để nghe "
                                     "chuyện mới mỗi ngày nhé!")}
        with patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", self.CTA):
            narration = main_drama.build_narration(rewrite)
        self.assertNotIn("Follow để nghe", narration)

    def test_empty_rewrite_gets_no_cta(self):
        with patch.object(main_drama.config, "DRAMA_SUBSCRIBE_CTA", self.CTA):
            self.assertEqual(main_drama.build_narration({}), "")


class RenderBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dbpath = os.path.join(self.tmp, "test.db")
        self._patch = patch.object(db.config, "DB_PATH", self.dbpath)
        self._patch.start()
        db.init_db()
        migrate.migrate_up()

    def tearDown(self):
        self._patch.stop()

    def _make_story(self, rewritten=None, status="approved"):
        from storage.stories import insert_story, update_status
        story_id = insert_story("reddit", f"src_{id(self)}_{status}", "raw")
        rewritten_json = (json.dumps(rewritten, ensure_ascii=False)
                          if isinstance(rewritten, dict) else rewritten)
        update_status(story_id, status, rewritten_content=rewritten_json)
        from storage.stories import get_story
        return get_story(story_id)


class TestRenderGuards(RenderBase):
    def test_malformed_rewrite_flags_needs_review(self):
        story = self._make_story(rewritten="not { json")
        result = main_drama._render_story(story)
        self.assertIsNone(result)
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "needs_review")

    def test_empty_narration_flags_needs_review(self):
        story = self._make_story(rewritten={"title": "t", "script": ""})
        self.assertIsNone(main_drama._render_story(story))
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "needs_review")

    def test_resume_guard_skips_story_with_existing_video(self):
        story = self._make_story(rewritten={"title": "t", "script": "s"})
        db.insert_video(video_type="short", script_text="s", track="drama",
                        story_id=story["id"])
        with patch.object(main_drama, "_render_story") as render:
            created = main_drama.render_approved_stories(limit=5)
        render.assert_not_called()
        self.assertEqual(created, [])

    def test_limit_respected(self):
        for i in range(3):
            from storage.stories import insert_story, update_status
            sid = insert_story("reddit", f"limit_{i}", "raw")
            update_status(sid, "approved",
                          rewritten_content=json.dumps({"title": "t", "script": "s"}))
        with patch.object(main_drama, "_render_story",
                          side_effect=[101, 102, 103]) as render:
            created = main_drama.render_approved_stories(limit=2)
        self.assertEqual(len(created), 2)
        self.assertEqual(render.call_count, 2)


class TestRenderRotation(RenderBase):
    def _seed(self, number, fmt="narrative", *, legacy=False):
        from storage.stories import get_story, insert_story, update_status

        story_id = insert_story("reddit", f"rotation-{number}", f"Story {number}")
        rewrite = {"script": f"Chuyện {number}", "narrative_format": fmt}
        if fmt != "narrative" and not legacy:
            rewrite["dialogue"] = [
                {"speaker": speaker, "display_name": name, "text": f"Lượt {i}"}
                for i, (speaker, name) in enumerate([("A", "Mai"), ("B", "Tuấn")] * 3)
            ]
        update_status(story_id, "approved", rewritten_content=json.dumps(rewrite))
        return get_story(story_id)

    def _record_video(self, status, *, story_id=None):
        video_id = db.insert_video(video_type="short", script_text="s", track="drama",
                                   destination="drama_youtube", story_id=story_id)
        db.update_video_paths(video_id, video_path=f"/tmp/video-{video_id}.mp4")
        db.update_video_status(video_id, status)
        return video_id

    @unittest.skip("Replaced by the 6-cycle tests in TestRenderCycle6")
    def test_ten_runs_include_both_dialogue_formats_and_ignore_draft_and_failed(self):
        from storage.stories import update_status

        self._record_video("draft")
        self._record_video("failed")
        conversation = self._seed(1, "conversation")
        debate = self._seed(2, "debate")
        self._seed(3, "conversation", legacy=True)
        for number in range(100, 104):
            stuck = self._seed(number, "conversation")
            self._record_video("draft", story_id=stuck["id"])
        rendered = []

        def render(story):
            rendered.append(story["id"])
            video_id = self._record_video("approved", story_id=story["id"])
            update_status(story["id"], "produced")
            return video_id

        with patch.object(main_drama.config, "DRAMA_VIDEOS_PER_RUN", 1), \
             patch.object(main_drama, "_render_budget", return_value=1), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_render_story", side_effect=render):
            for number in range(4, 14):
                self._seed(number)
                self.assertEqual(len(main_drama.render_approved_stories()), 1)

        self.assertEqual(rendered[4], conversation["id"])
        self.assertEqual(rendered[9], debate["id"])
        self.assertEqual(len(set(rendered)), 10)

    def test_missing_due_format_falls_back_to_available_story(self):
        fallback = self._seed(1, "conversation", legacy=True)
        with patch.object(main_drama, "_render_budget", return_value=1), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_render_story", return_value=42) as render:
            self.assertEqual(main_drama.render_approved_stories(limit=1), [42])
        self.assertEqual(render.call_args.args[0]["id"], fallback["id"])


class TestRenderCycle6(RenderBase):
    KEY = "drama_youtube.render_cycle_position"

    def _seed(self, key, fmt):
        from storage.stories import get_story, insert_story, update_status
        sid = insert_story("reddit", f"c6-{key}", f"Story {key} " + "x" * 40)
        rewrite = {"script": f"Chuyện {key}", "narrative_format": fmt}
        if fmt != "narrative":
            rewrite["dialogue"] = [
                {"speaker": s, "display_name": n, "text": f"Lượt {i}"}
                for i, (s, n) in enumerate([("A", "Mai"), ("B", "Tuấn")] * 3)]
        update_status(sid, "approved", rewritten_content=json.dumps(rewrite))
        return get_story(sid)

    def _run(self, render):
        with patch.object(main_drama, "_render_budget", return_value=1), \
             patch.object(main_drama, "_reschedule_unqueued_videos"), \
             patch.object(main_drama, "_dispatch_stuck_videos"), \
             patch.object(main_drama, "_render_story", side_effect=render):
            summary = {}
            main_drama.render_approved_stories(limit=1, summary=summary)
        return summary

    def test_six_runs_follow_cycle_and_seventh_wraps(self):
        from storage.pipeline_state import get_int
        for i in range(4):
            self._seed(f"n{i}", "narrative")
        for i in range(4):
            self._seed(f"n{i + 4}", "narrative")
        for i in range(2):
            self._seed(f"c{i}", "conversation")
            self._seed(f"d{i}", "debate")
        formats = []

        def render(story):
            formats.append(main_drama._render_format(story))
            db.insert_video(video_type="short", script_text="s", track="drama",
                            story_id=story["id"])
            return len(formats)

        for _ in range(7):
            self._run(render)
        self.assertEqual(formats, ["conversation", "narrative", "narrative", "debate",
                                   "narrative", "narrative", "conversation"])
        self.assertEqual(get_int(self.KEY), 1)

    def test_missing_state_starts_with_conversation_despite_existing_videos(self):
        for _ in range(7):
            vid = db.insert_video(video_type="short", script_text="s", track="drama",
                                  destination="drama_youtube")
            db.update_video_paths(vid, video_path="/tmp/x.mp4")
            db.update_video_status(vid, "approved")
        self._seed("n", "narrative")
        conv = self._seed("c", "conversation")
        picked = []
        self._run(lambda s: picked.append(s["id"]) or 1)
        self.assertEqual(picked, [conv["id"]])

    def test_missing_debate_falls_back_and_keeps_position(self):
        from storage.pipeline_state import get_int, set_int
        set_int(self.KEY, 3)
        narr = self._seed("n", "narrative")
        picked = []
        summary = self._run(lambda s: picked.append(s["id"]) or 1)
        self.assertEqual(picked, [narr["id"]])
        self.assertEqual(get_int(self.KEY), 3)
        self.assertIn("debate", summary["render_notes"][0])
        debate = self._seed("d", "debate")
        picked.clear()
        self._run(lambda s: picked.append(s["id"]) or 2)
        self.assertEqual(picked, [debate["id"]])
        self.assertEqual(get_int(self.KEY), 4)

    def test_failed_render_keeps_position(self):
        from storage.pipeline_state import get_int, set_int
        set_int(self.KEY, 1)
        self._seed("n", "narrative")
        self._run(lambda s: None)
        self.assertEqual(get_int(self.KEY), 1)


class TestRenderHappyPath(RenderBase):
    def test_full_render_flow(self):
        rewrite = {
            "title": "Mẹ chồng gây sốc",
            "hook": "Không ai ngờ được!",
            "script": "Chuyện là thế này, tôi tên Mai...",
            "vn_commentary": "Ở Việt Nam mình chuyện này...",
            "thumbnail_prompt": "shocked woman",
            "tags": ["mẹ chồng", "drama"],
        }
        story = self._make_story(rewritten=rewrite)

        def fake_tts(text, track, output_path):
            with open(output_path, "wb") as f:
                f.write(b"audio")
            return output_path

        def fake_srt(text, duration, output_path):
            with open(output_path, "w") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nx\n")
            return output_path

        def fake_compose(audio, srt, output_path, **kwargs):
            with open(output_path, "wb") as f:
                f.write(b"video")
            return output_path

        with patch.object(db.config, "VIDEO_OUTPUT_DIR", self.tmp), \
             patch("video.tts_client.synthesize_for_track", side_effect=fake_tts), \
             patch("video.tts_client.get_audio_duration", return_value=60.0), \
             patch("video.subtitle_generator.generate_srt", side_effect=fake_srt), \
             patch("video.drama_composer.compose_drama_video",
                   side_effect=fake_compose) as compose, \
             patch("notifier.review_bot.auto_dispatch", return_value=True) as dispatch:
            video_id = main_drama._render_story(story)

        self.assertIsNotNone(video_id)
        video = db.get_video(video_id)
        self.assertEqual(video["story_id"], story["id"])
        self.assertEqual(video["track"], "drama")
        self.assertEqual(video["destination"], "drama_youtube")
        self.assertEqual(video["status"], "ready")
        self.assertTrue(os.path.exists(video["video_path"]))
        # narration chứa cả hook lẫn commentary
        self.assertIn("Không ai ngờ được!", video["script_text"])
        self.assertIn("Ở Việt Nam mình", video["script_text"])
        # hashtags sinh từ tags (bỏ dấu cách)
        self.assertIn("#mẹchồng", video["tiktok_hashtags"])
        # story chuyển 'produced'; narrative chỉ dùng cho audio/subtitle,
        # không bị đưa vào composer để tạo màn hình toàn văn.
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "produced")
        self.assertNotIn("vn_commentary", compose.call_args.kwargs)
        dispatch.assert_called_once_with(video_id)

    def test_dialogue_tts_failure_marks_story_for_review_without_composing(self):
        turns = [{"speaker": "AB"[i % 2], "display_name": ("An", "Bình")[i % 2],
                  "text": f"Lượt nói thứ {i}."} for i in range(6)]
        story = self._make_story(rewritten={"title": "t", "script": "nội dung",
                                            "narrative_format": "debate", "dialogue": turns})
        with patch.object(db.config, "VIDEO_OUTPUT_DIR", self.tmp), \
             patch("video.tts_client.text_to_speech", return_value=None), \
             patch("video.drama_composer.compose_drama_video") as compose:
            self.assertIsNone(main_drama._render_story(story))
            compose.assert_not_called()
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "needs_review")

    def test_tts_failure_marks_video_failed_and_story_retryable(self):
        story = self._make_story(rewritten={"title": "t", "script": "nội dung"})
        with patch.object(db.config, "VIDEO_OUTPUT_DIR", self.tmp), \
             patch("video.tts_client.synthesize_for_track", return_value=None):
            self.assertIsNone(main_drama._render_story(story))
        from storage.stories import get_story
        self.assertEqual(get_story(story["id"])["status"], "approved")
        videos = db.get_videos_by_story(story["id"])
        self.assertEqual([v["status"] for v in videos], ["failed"])
        # row 'failed' KHÔNG chặn retry — lần chạy sau story được render lại
        with patch.object(main_drama, "_render_story", return_value=42) as render:
            created = main_drama.render_approved_stories(limit=1)
        render.assert_called_once()
        self.assertEqual(created, [42])


class TestDispatchStuckVideos(RenderBase):
    def test_ready_drama_video_gets_redispatched(self):
        # auto_dispatch từng fail (Telegram/scheduler down) → video kẹt 'ready',
        # story đã 'produced' — render run sau phải tự dispatch lại (Codex PR #70).
        video_id = db.insert_video(video_type="short", script_text="x",
                                   track="drama", destination="drama_youtube")
        db.update_video_status(video_id, "ready")
        with patch("notifier.review_bot.auto_dispatch", return_value=True) as dispatch:
            main_drama.render_approved_stories(limit=0)
        dispatch.assert_called_once_with(video_id)

    def test_ai_ready_videos_not_touched(self):
        video_id = db.insert_video(video_type="short", script_text="x")  # track ai
        db.update_video_status(video_id, "ready")
        with patch("notifier.review_bot.auto_dispatch") as dispatch:
            main_drama.render_approved_stories(limit=0)
        dispatch.assert_not_called()


class TestStockedRewrite(RenderBase):
    def _stock(self, n, c, d):
        return {"narrative": n, "conversation": c, "debate": d}

    def _pending(self, k):
        from storage.stories import insert_story, update_status
        self._pending_calls = getattr(self, "_pending_calls", 0) + 1
        for i in range(k):
            sid = insert_story("reddit",
                               f"stock_{self._pending_calls}_{i}",
                               f"raw story body number {self._pending_calls}-{i} " + "x" * 40)
            update_status(sid, "pending", rubric_score=5, quality_score=83)

    def _run(self, stock, side_effect=None):
        from processors import drama_rewriter
        self._pending(3)
        with patch("storage.stories.count_approved_unused_by_format",
                   return_value=stock), \
             patch.object(drama_rewriter, "rewrite_story",
                          side_effect=side_effect or (lambda sid, force_format=None: {"x": 1})) as rw:
            res = drama_rewriter.rewrite_for_stock()
        return res, rw

    def test_narrative_stock_blocks_narrative(self):
        res, rw = self._run(self._stock(1, 4, 4))
        self.assertEqual(rw.call_count, 0)

    def test_dialogue_stock_thresholds(self):
        res, rw = self._run(self._stock(1, 3, 3))
        self.assertEqual(res["generated"]["conversation"], 1)
        self.assertEqual(res["generated"]["debate"], 1)
        res, rw = self._run(self._stock(1, 4, 4))
        self.assertEqual(rw.call_count, 0)

    def test_failures_retried_three_times(self):
        res, rw = self._run(self._stock(1, 0, 4),
                            side_effect=RuntimeError("boom"))
        self.assertEqual(res["attempts"]["conversation"], 3)

    def test_run_daily_records_inventory(self):
        with patch("processors.drama_rewriter.rewrite_for_stock",
                   return_value={"attempts": {}, "generated": {},
                                 "approved": 0, "needs_review": 0}), \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["rewrite"])
        for key in ("inventory_before", "inventory_after"):
            self.assertEqual(set(summary[key]),
                             {"narrative", "conversation", "debate"})


class TestRunDaily(RenderBase):
    def setUp(self):
        super().setUp()
        # Bước collect gọi cả nguồn Arctic Shift (Story 3). Test không được
        # chạm mạng thật: mặc định nguồn này trả 0; test nào cần thì tự patch.
        p = patch("collectors.arctic_drama_collector.collect_all_arctic",
                  return_value=0)
        p.start()
        self.arctic_patch = p
        self.addCleanup(p.stop)

    def test_rewrite_summary_counts_saved_outcomes_including_parse_failure(self):
        from processors import drama_rewriter
        from storage.stories import insert_story, update_status

        ids = [
            insert_story("reddit", f"rewrite-{i}", f"Draft {i}")
            for i in range(4)
        ]
        for story_id in ids:
            update_status(story_id, "pending", rubric_score=5, quality_score=83)
        outcomes = dict(zip(ids, [
            ("approved", {"script": "ok"}),
            ("needs_review", {"script": "invalid"}),
            ("needs_review", None),
            ("pending", None),
        ]))

        def rewrite(story_id):
            status, result = outcomes[story_id]
            if status != "pending":
                update_status(story_id, status, rewritten_content=json.dumps(result))
            return result

        with patch.object(drama_rewriter, "rewrite_story", side_effect=rewrite), \
             patch("processors.drama_rewriter.rewrite_for_stock",
                   side_effect=lambda: dict(
                       drama_rewriter.rewrite_all_scored_detailed()._asdict(),
                       attempts={})), \
             patch.object(main_drama, "_send_summary_safe") as send:
            summary = main_drama.run_daily(steps=["rewrite"])
        self.assertEqual(summary["rewritten"], 1)
        self.assertEqual(summary["rewrite_needs_review"], 2)
        send.assert_called_once_with(summary)

    def test_step_errors_collected_not_raised(self):
        with patch.object(main_drama, "render_approved_stories",
                          side_effect=RuntimeError("render boom")), \
             patch.object(main_drama, "_send_summary_safe") as summ:
            summary = main_drama.run_daily(steps=["render"])
        self.assertEqual(summary["errors"], ["render: render boom"])
        summ.assert_called_once()

    def test_only_selected_steps_run(self):
        with patch.object(main_drama, "render_approved_stories",
                          return_value=[]) as render, \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["render"])
        render.assert_called_once()
        self.assertNotIn("collected", summary)
        self.assertNotIn("scored", summary)

    def test_hf_unavailable_is_soft_skip_not_summary_error(self):
        # PA1 (issue #90): a "dataset viewer unavailable" HF failure must NOT
        # spam the daily summary — it's a soft condition covered by the backfill.
        import collectors.hf_drama_importer as hf
        with patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", True), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy", return_value=0), \
             patch("collectors.hf_drama_importer.import_daily",
                   side_effect=hf.HFDatasetUnavailableError("viewer down")), \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect"])
        self.assertEqual(summary["collected"], 0)
        self.assertEqual(summary["errors"], [])  # soft-skipped, not surfaced

    def test_collect_step_cleans_content_duplicates(self):
        """Bước collect tự dọn bản trùng CŨ trước khi chấm điểm (issue #120):
        story trùng bị loại ở đây thì không tốn call Haiku, cũng không thể lọt
        tới render rồi đăng lại nội dung đã lên sóng."""
        import storage.stories as stories
        body = ("aita for not feeling capable of listening to the details of my "
                "mothers childhood abuse, she keeps bringing it up every dinner")
        pending_id = stories.insert_story(source="huggingface",
                                          source_id="aita_csv_9nlh04",
                                          raw_content=body, track="drama")
        conn = db.get_connection()
        conn.execute(
            "INSERT INTO stories (source, source_id, raw_content, track, status, "
            "content_hash) VALUES ('huggingface', 'hf_ds_9nlh04', ?, 'drama', "
            "'produced', ?)", (body, stories.content_fingerprint(body)))
        conn.commit()
        conn.close()

        with patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", False), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy", return_value=0), \
             patch("collectors.gsheet_drama_importer.collect_all_gsheet", return_value=0), \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect"])
        self.assertEqual(summary["duplicates_removed"], 1)
        self.assertEqual(stories.get_story(pending_id)["status"],
                         stories.DUPLICATE_STATUS)

    def _seed_scored(self, n):
        from storage.stories import insert_story, update_status
        for i in range(n):
            sid = insert_story("reddit", f"stock_{i}", f"raw {i}")
            update_status(sid, "pending", rubric_score=5, quality_score=83)

    def test_collect_score_skipped_when_stock_enough(self):
        self._seed_scored(3)
        with patch.object(main_drama.config, "DRAMA_SCORED_STOCK_MIN", 3), \
             patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", True), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy") as lm, \
             patch("collectors.hf_drama_importer.import_daily") as hf, \
             patch("processors.drama_scorer.score_all_pending") as sc, \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect", "score"])
        lm.assert_not_called()
        hf.assert_not_called()
        sc.assert_not_called()
        self.assertEqual(summary["errors"], [])
        self.assertNotIn("collected", summary)
        self.assertNotIn("scored", summary)
        skipped = summary["collect_score_skipped"]
        self.assertTrue(skipped["reason"])
        self.assertEqual(skipped["scored_unused"], 3)
        self.assertEqual(skipped["threshold"], 3)

    def test_collect_score_runs_when_stock_below_threshold(self):
        self._seed_scored(2)
        with patch.object(main_drama.config, "DRAMA_SCORED_STOCK_MIN", 3), \
             patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", False), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy",
                   return_value=0) as lm, \
             patch("collectors.gsheet_drama_importer.collect_all_gsheet",
                   return_value=0), \
             patch("processors.drama_scorer.score_all_pending",
                   return_value=0) as sc, \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect", "score"])
        lm.assert_called_once()
        sc.assert_called_once()
        self.assertIn("collected", summary)
        self.assertIn("scored", summary)
        self.assertNotIn("collect_score_skipped", summary)

    def _run_collect(self, stock_min=0):
        with patch.object(main_drama.config, "DRAMA_SCORED_STOCK_MIN", stock_min), \
             patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", False), \
             patch.object(main_drama.config, "ARCTIC_ENABLED", True), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy", return_value=0), \
             patch("collectors.gsheet_drama_importer.collect_all_gsheet", return_value=0), \
             patch("notifier.telegram_bot.send_alert") as send:
            summary = main_drama.run_daily(steps=["collect"])
        return summary, send.call_args[0][0]

    def test_arctic_outage_reported_once_then_recovery(self):
        from collectors import arctic_drama_collector as ac
        # setUp thay cả collector bằng mock; test này cần hàm thật, chỉ giả mạng.
        self.arctic_patch.stop()
        down = ac.ArcticFetchError("HTTP 500")
        with patch.object(ac, "_get", side_effect=down):
            summary, text = self._run_collect()
            self.assertEqual(summary["errors"], [])
            self.assertIn("Arctic Shift đang hỏng", text)
        with patch.object(ac, "_get", side_effect=down) as get:
            summary, text = self._run_collect()
            self.assertEqual(get.call_count, 1)
            self.assertEqual(summary["errors"], [])
            self.assertNotIn("Arctic", text)
        # Nguồn sống lại đúng ngày kho đủ truyện (bỏ qua thu thập): vẫn phải biết.
        self._seed_scored(1)
        with patch.object(ac, "_get", return_value={"data": [{"id": "x"}]}) as get:
            summary, text = self._run_collect(stock_min=1)
            self.assertEqual(get.call_count, 1)
            self.assertIn("collect_score_skipped", summary)
            self.assertIn("Arctic Shift đã hoạt động lại", text)
        with patch.object(ac, "collect_all_arctic", return_value=2) as collect:
            summary, text = self._run_collect()
            collect.assert_called_once()
            self.assertEqual(summary["collected"], 2)
            self.assertNotIn("Arctic", text)

    def test_collect_never_calls_reddit(self):
        fake = MagicMock()
        fake.collect_all_drama.side_effect = AssertionError("reddit called")
        with patch.dict(sys.modules, {"collectors.reddit_drama_collector": fake}), \
             patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", False), \
             patch.object(main_drama.config, "DRAMA_SCORED_STOCK_MIN", 0), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy", return_value=1) as lm, \
             patch("collectors.gsheet_drama_importer.collect_all_gsheet", return_value=2) as gs, \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect"])
        fake.collect_all_drama.assert_not_called()
        lm.assert_called_once()
        gs.assert_called_once()
        self.assertEqual(summary["collected"], 3)
        self.assertEqual(summary["errors"], [])

    def test_hf_hard_error_is_surfaced_in_summary(self):
        import collectors.hf_drama_importer as hf
        with patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", True), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy", return_value=0), \
             patch("collectors.hf_drama_importer.import_daily",
                   side_effect=hf.HFImportError("real bug")), \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect"])
        self.assertTrue(any("collect[hf]" in e for e in summary["errors"]))

    def test_hf_daily_always_uses_cursor_mode(self):
        # HF_DRAMA_DAILY_MODE is ignored: the daily step always uses import_daily.
        with patch.object(main_drama.config, "HF_DRAMA_DAILY_ENABLED", True), \
             patch.object(main_drama.config, "HF_DRAMA_DAILY_MODE", "newest", create=True), \
             patch.object(main_drama.config, "DRAMA_SCORED_STOCK_MIN", 0), \
             patch("collectors.lemmy_drama_collector.collect_all_lemmy", return_value=0), \
             patch("collectors.gsheet_drama_importer.collect_all_gsheet", return_value=0), \
             patch("collectors.hf_drama_importer.import_daily", return_value=2) as daily, \
             patch("collectors.hf_drama_importer.import_dataset") as ds, \
             patch.object(main_drama, "_send_summary_safe"):
            summary = main_drama.run_daily(steps=["collect"])
        daily.assert_called_once_with(limit=main_drama.config.HF_DAILY_LIMIT)
        ds.assert_not_called()
        self.assertEqual(summary["collected"], 2)


if __name__ == "__main__":
    unittest.main()


class TestRenderBudget(RenderBase):
    """Backpressure issue #115: không render nhiều hơn sức đăng của queue."""

    def _approved_stories(self, n):
        from storage.stories import insert_story, update_status
        for i in range(n):
            sid = insert_story("reddit", f"budget_{i}", "raw")
            update_status(sid, "approved",
                          rewritten_content=json.dumps({"title": "t", "script": "s"}))

    def test_render_skipped_when_queue_full(self):
        self._approved_stories(2)
        with patch("scheduler.post_scheduler.queue_capacity", return_value=0), \
             patch.object(main_drama, "_render_story") as render:
            created = main_drama.render_approved_stories(limit=2)
        render.assert_not_called()
        self.assertEqual(created, [])

    def test_render_capped_to_free_slots(self):
        self._approved_stories(3)
        with patch("scheduler.post_scheduler.queue_capacity", return_value=1), \
             patch.object(main_drama, "_render_story", side_effect=[101]) as render:
            created = main_drama.render_approved_stories(limit=3)
        self.assertEqual(created, [101])
        self.assertEqual(render.call_count, 1)

    def test_capacity_lookup_failure_falls_back_to_limit(self):
        # Backpressure là tối ưu chi phí — lỗi tra cứu KHÔNG được dừng pipeline.
        self._approved_stories(1)
        with patch("scheduler.post_scheduler.queue_capacity",
                   side_effect=RuntimeError("db chưa migrate")), \
             patch.object(main_drama, "_render_story", side_effect=[101]) as render:
            created = main_drama.render_approved_stories(limit=1)
        self.assertEqual(created, [101])
        render.assert_called_once()

    def test_unqueued_videos_rescheduled_before_render(self):
        with patch("scheduler.post_scheduler.reschedule_unqueued",
                   return_value=1) as sweep:
            main_drama.render_approved_stories(limit=0)
        sweep.assert_called_once_with(track="drama")
