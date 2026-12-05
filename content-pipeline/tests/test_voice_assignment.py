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


if __name__ == "__main__":
    unittest.main()
