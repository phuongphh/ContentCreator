import importlib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_KEYS = ("TTS_VOICE_ID_DRAMA_NARRATOR", "TTS_VOICE_ID_DRAMA_FEMALE",
         "TTS_VOICE_ID_DRAMA_MALE", "TTS_VOICES_DRAMA_FEMALE_EXTRA",
         "TTS_VOICES_DRAMA_MALE_EXTRA")


def _cfg(env=None):
    env = env or {}
    with mock.patch.dict(os.environ, env, clear=False):
        for k in _KEYS:
            if k not in env:
                os.environ.pop(k, None)
        import config
        return importlib.reload(config)


class VoiceAssignmentTest(unittest.TestCase):
    def tearDown(self):
        _cfg()

    def test_defaults_no_env(self):
        cfg = _cfg()
        self.assertEqual(cfg.TTS_VOICES_DRAMA_FEMALE_EXTRA, [])
        self.assertEqual(cfg.pick_dialogue_voices(["F", "M"]),
                         (cfg.TTS_VOICE_ID_DRAMA_FEMALE, cfg.TTS_VOICE_ID_DRAMA_MALE))
        a, b = cfg.pick_dialogue_voices(["F", "F"])
        self.assertEqual((a, b), (cfg.TTS_VOICE_ID_DRAMA_FEMALE,) * 2)
        self.assertEqual(cfg.pick_dialogue_voices(None)[0], cfg.TTS_VOICE_ID_DRAMA_FEMALE)

    def test_two_female(self):
        cfg = _cfg({"TTS_VOICE_ID_DRAMA_FEMALE": "F0",
                    "TTS_VOICES_DRAMA_FEMALE_EXTRA": "F1, F2"})
        for _ in range(20):
            a, b = cfg.pick_dialogue_voices(["F", "F"])
            self.assertEqual(a, "F0")
            self.assertIn(b, ("F1", "F2"))

    def test_two_male(self):
        cfg = _cfg({"TTS_VOICE_ID_DRAMA_MALE": "M0",
                    "TTS_VOICES_DRAMA_MALE_EXTRA": "M1,M2"})
        for _ in range(20):
            a, b = cfg.pick_dialogue_voices(["M", "M"])
            self.assertEqual(a, "M0")
            self.assertIn(b, ("M1", "M2"))

    def test_mixed_exact_defaults(self):
        cfg = _cfg({"TTS_VOICE_ID_DRAMA_FEMALE": "F0", "TTS_VOICE_ID_DRAMA_MALE": "M0",
                    "TTS_VOICES_DRAMA_FEMALE_EXTRA": "F1"})
        self.assertEqual(cfg.pick_dialogue_voices(["F", "M"]), ("F0", "M0"))
        self.assertEqual(cfg.pick_dialogue_voices(["M", "F"]), ("M0", "F0"))

    def test_narrator_follows_env_and_debate_parity(self):
        _cfg({"TTS_VOICE_ID_DRAMA_NARRATOR": "NARR1"})
        from video import drama_composer as dc
        self.assertEqual(dc.voice_for_speaker("N", "conversation"), "NARR1")
        self.assertEqual(dc.voice_for_speaker("N", "debate"), "NARR1")
        _cfg({"TTS_VOICE_ID_DRAMA_NARRATOR": "NARR2"})
        self.assertEqual(dc.voice_for_speaker("N", "debate"), "NARR2")
        vm = dc.resolve_dialogue_voices({"A": "F", "B": "M"})
        self.assertEqual(dc.voice_for_speaker("A", "debate", vm), vm["A"])

    def test_narrative_unchanged(self):
        _cfg()
        from video import drama_composer as dc
        self.assertEqual(dc.voice_for_speaker("A", "conversation"), "Mai Anh")


def _turns(genders, n=6):
    return [{"speaker": "AB"[i % 2], "display_name": ("Lan", "Hoa")[i % 2],
             "gender": genders[i % 2], "text": f"câu {i}"} for i in range(n)]


class SameGenderFallbackSynthesisTest(unittest.TestCase):
    """Codex P2 on PR #186: empty extra list must not block a same-gender render."""

    def tearDown(self):
        _cfg()

    def test_two_females_without_extra_voices_still_synthesize(self):
        _cfg({"TTS_VOICE_ID_DRAMA_FEMALE": "F0"})
        from video import drama_composer as dc
        calls = []

        def synth(text, voice, path):
            calls.append(voice)
            return False  # stop at the first TTS call; reaching it = validated

        result = dc.synthesize_dialogue(_turns(["F", "F"]), "/tmp/out.mp3",
                                        synth=synth, narrative_format="debate")
        self.assertIsNone(result)  # only because synth returned False
        self.assertEqual(calls, ["F0"])

    def test_shared_voice_only_allowed_for_that_fallback(self):
        _cfg()
        from video import drama_composer as dc
        same = {"A": "X", "B": "X"}
        turns = _turns(["F", "M"])
        self.assertIn("speakers must use distinct voices",
                      dc.validate_dialogue_voices(turns, "conversation", same))
        self.assertEqual(
            dc.validate_dialogue_voices(turns, "conversation", same,
                                        allow_shared_voice=True), [])


class NarratorTurnsTest(unittest.TestCase):
    """Codex P2 on PR #186: hook/commentary/CTA are read by the narrator voice."""

    def tearDown(self):
        _cfg()

    def test_build_narration_adds_narrator_turns_around_dialogue(self):
        _cfg({"TTS_VOICE_ID_DRAMA_NARRATOR": "NARR"})
        import main_drama
        from video import drama_composer as dc
        dialogue = _turns(["F", "M"])
        narration = main_drama.build_narration({
            "hook": "Một bí mật làm cả nhà rối tung.",
            "vn_commentary": "Bạn sẽ làm gì? Follow để nghe chuyện đời mỗi ngày.",
        }, dialogue)
        self.assertEqual([t["speaker"] for t in dialogue],
                         ["N"] + ["A", "B"] * 3 + ["N"])
        self.assertEqual(dialogue[0]["text"], "Một bí mật làm cả nhà rối tung.")
        self.assertIn("Follow", dialogue[-1]["text"])
        self.assertEqual(dialogue[1]["text"], "câu 0")  # character lines untouched
        # Every word spoken by TTS is in the stored narration (subtitles match).
        for t in dialogue:
            self.assertIn(t["text"], narration)
        self.assertEqual(dc.voice_for_speaker("N", "conversation"), "NARR")
        self.assertEqual(dc.validate_dialogue_voices(
            dialogue, "conversation", dc.resolve_dialogue_voices({"A": "F", "B": "M"})), [])

    def test_v3_closing_question_is_read_by_narrator(self):
        _cfg({"TTS_VOICE_ID_DRAMA_NARRATOR": "NARR"})
        import main_drama
        q = "Bạn chọn phe con dâu hay mẹ chồng?"
        rewrite = {"hook": "Một bí mật làm cả nhà rối tung.", "v3": True,
                   "question": {"text": q, "option_a": "", "option_b": ""}}
        # Stored the new way: the question is not in any character line.
        dialogue = _turns(["F", "M"])
        last_line = dialogue[-1]["text"]
        narration = main_drama.build_narration(rewrite, dialogue)
        self.assertEqual(dialogue[-1]["speaker"], "N")
        self.assertTrue(dialogue[-1]["text"].startswith(q))
        self.assertIn("Follow", dialogue[-1]["text"])
        self.assertEqual(dialogue[-2]["text"], last_line)
        self.assertEqual(narration.count(q), 1)
        for t in dialogue:
            self.assertIn(t["text"], narration)

    def test_v3_question_glued_to_last_character_line_moves_to_narrator(self):
        _cfg({"TTS_VOICE_ID_DRAMA_NARRATOR": "NARR"})
        import main_drama
        q = "Bạn chọn phe con dâu hay mẹ chồng?"
        rewrite = {"v3": True, "question": {"text": q}}
        # Scripts written before the fix: the question sits at the end of the last line.
        dialogue = _turns(["F", "M"])
        last_line = dialogue[-1]["text"]
        dialogue[-1]["text"] = last_line + " " + q
        narration = main_drama.build_narration(rewrite, dialogue)
        characters = [t for t in dialogue if t["speaker"] != "N"]
        self.assertEqual(characters[-1]["text"], last_line)
        self.assertFalse(any(q in t["text"] for t in characters))
        self.assertTrue(dialogue[-1]["text"].startswith(q))
        self.assertEqual(narration.count(q), 1)

    def test_old_writer_dialogue_gets_no_question_turn(self):
        _cfg()
        import main_drama
        dialogue = _turns(["F", "M"])
        main_drama.build_narration({"question": {"text": "Ai đúng?"}}, dialogue)
        self.assertFalse(any("Ai đúng?" in t["text"] for t in dialogue))

    def test_cta_only_closing_still_goes_to_narrator(self):
        _cfg()
        import main_drama
        dialogue = _turns(["M", "M"])
        main_drama.build_narration({}, dialogue)
        self.assertEqual(dialogue[0]["speaker"], "A")  # no hook -> no intro turn
        self.assertEqual(dialogue[-1]["speaker"], "N")
        self.assertEqual(dialogue[-1]["text"],
                         main_drama.config.DRAMA_SUBSCRIBE_CTA.strip())

    def test_narrator_has_no_lower_third(self):
        from video import drama_composer as dc
        turns = [{"speaker": "N", "display_name": "", "text": "x"},
                 {"speaker": "A", "display_name": "Lan", "text": "y"}]
        intervals = dc._scene_speaker_intervals(turns, [(0, 1), (1, 2)], 0, 2)
        self.assertEqual(list(intervals), ["Lan"])


if __name__ == "__main__":
    unittest.main()
