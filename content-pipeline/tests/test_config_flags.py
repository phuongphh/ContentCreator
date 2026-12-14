"""Tests for the video engine feature flags in config (Phase 0 / V0.3)."""
from __future__ import annotations

import importlib
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config


def _reload_config_ignoring_dotenv():
    """Reload config WITHOUT reading a developer's real `.env`.

    config.py calls `load_dotenv(override=True)`, so on a checkout whose `.env`
    sets e.g. TTS_API_VERSION=v2 every `importlib.reload(config)` re-applies it
    over whatever the test put in (or removed from) os.environ — making
    default/override assertions depend on the machine. Stubbing load_dotenv for
    the duration of the reload keeps os.environ the only input.
    """
    with patch("dotenv.load_dotenv", lambda *a, **kw: False):
        importlib.reload(config)


class TestFlagDefaults(unittest.TestCase):
    """With no env overrides, flags must equal the legacy behaviour."""

    def setUp(self):
        # Reload config with a clean env so defaults are deterministic.
        self._saved = {}
        for key in ("SUBTITLE_TIMING_MODE", "BACKGROUND_MODE", "TTS_PROVIDER",
                    "TTS_API_URL",
                    "ENABLE_BGM", "TTS_ALLOW_INSECURE_SSL", "BURN_SUBTITLES"):
            self._saved[key] = os.environ.pop(key, None)
        _reload_config_ignoring_dotenv()

    def tearDown(self):
        for key, val in self._saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        importlib.reload(config)

    def test_subtitle_timing_default_is_wordcount(self):
        self.assertEqual(config.SUBTITLE_TIMING_MODE, "wordcount")

    def test_background_default_is_single(self):
        self.assertEqual(config.BACKGROUND_MODE, "single")

    def test_tts_provider_default_is_nuitruc(self):
        self.assertEqual(config.TTS_PROVIDER, "nuitruc")

    def test_tts_api_url_default(self):
        self.assertEqual(config.TTS_API_URL, "https://tts.nuitruc.ai/api/tts")

    def test_v2_names_not_read_and_legacy_env_ignored(self):
        legacy = {"TTS_API_VERSION": "v2", "TTS_V2_API_URL": "x",
                  "TTS_V2_MODEL": "m", "TTS_V2_CFG_VALUE": "3.0",
                  "TTS_V2_INFERENCE_TIMESTEPS": "5", "TTS_V2_TIMEOUT": "9"}
        with patch.dict(os.environ, legacy):
            _reload_config_ignoring_dotenv()
        self.assertEqual(config.tts_profile_for_track("ai")[1], 1.0)
        for name in legacy:
            self.assertFalse(hasattr(config, name), name)

    def test_no_source_reads_removed_names(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        names = ("TTS_API_VERSION", "TTS_V2_API_URL", "TTS_V2_MODEL",
                 "TTS_V2_CFG_VALUE", "TTS_V2_INFERENCE_TIMESTEPS",
                 "TTS_V2_TIMEOUT")
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ("tests", ".git")]
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                with open(os.path.join(dirpath, fn), encoding="utf-8") as f:
                    text = f.read()
                for name in names:
                    self.assertNotIn(name, text, f"{name} in {fn}")

    def test_removed_variables_absent(self):
        for name in ("COMPOSER_ENGINE", "REDDIT_ENABLED", "REDDIT_CLIENT_ID",
                     "LEMMY_QA_COMMUNITIES", "TWITTER_BEARER_TOKEN",
                     "PRODUCTHUNT_API_TOKEN", "TIKTOK_ACCESS_TOKEN", "TIKTOK_TOKEN",
                     "TIKTOK_OPEN_ID", "YOUTUBE_AI_CHANNEL_ID",
                     "YOUTUBE_DRAMA_CHANNEL_ID", "HF_DRAMA_DAILY_MODE"):
            self.assertFalse(hasattr(config, name), name)

    def test_validate_flags_source_has_no_removed_names(self):
        import inspect
        src = inspect.getsource(config.validate_flags)
        for name in ("COMPOSER_ENGINE", "REDDIT", "LEMMY_QA", "TIKTOK"):
            self.assertNotIn(name, src)

    def test_bgm_default_off(self):
        self.assertFalse(config.ENABLE_BGM)

    def test_insecure_ssl_default_off(self):
        self.assertFalse(config.TTS_ALLOW_INSECURE_SSL)

    def test_burn_subtitles_default_all(self):
        self.assertEqual(config.BURN_SUBTITLES, "all")


class TestTtsProfileForTrack(unittest.TestCase):
    """config.tts_profile_for_track — single source of truth voice+speed/track."""

    def _reload_with(self, **env):
        """Reload config with *env* applied (và dọn lại sau test)."""
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update({k: v for k, v in env.items()})

        def restore():
            for key, val in saved.items():
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
            importlib.reload(config)

        self.addCleanup(restore)
        _reload_config_ignoring_dotenv()

    def test_defaults_ai_and_drama(self):
        os.environ.pop("TTS_VOICE_SPEED_AI", None)
        self._reload_with(TTS_VOICE_SPEED_DRAMA="")
        os.environ.pop("TTS_VOICE_SPEED_AI", None)
        _reload_config_ignoring_dotenv()
        self.assertEqual(config.tts_profile_for_track("ai"), ("voice1", 1.0))
        self.assertEqual(config.tts_profile_for_track("drama"),
                         ("preset_my_duyen", 1.0))

    def test_env_speed_wins_over_version_default(self):
        self._reload_with(TTS_VOICE_SPEED_AI="1.2")
        self.assertEqual(config.tts_profile_for_track("ai")[1], 1.2)

    def test_env_override(self):
        with patch.multiple(config, TTS_VOICE_ID_AI="custom", TTS_VOICE_SPEED_AI=2.0):
            self.assertEqual(config.tts_profile_for_track("ai"), ("custom", 2.0))

    def test_empty_voice_becomes_none(self):
        with patch.object(config, "TTS_VOICE_ID_DRAMA", ""):
            voice, speed = config.tts_profile_for_track("drama")
        self.assertIsNone(voice)

    def test_unknown_track_uses_global(self):
        with patch.multiple(config, TTS_VOICE_ID="g", TTS_VOICE_SPEED=1.1):
            self.assertEqual(config.tts_profile_for_track("zzz"), ("g", 1.1))


class TestShouldBurnSubtitles(unittest.TestCase):
    def _with_mode(self, mode):
        return patch.object(config, "BURN_SUBTITLES", mode)

    def test_all_burns_both(self):
        with self._with_mode("all"):
            self.assertTrue(config.should_burn_subtitles("short"))
            self.assertTrue(config.should_burn_subtitles("long"))

    def test_short_only(self):
        with self._with_mode("short_only"):
            self.assertTrue(config.should_burn_subtitles("short"))
            self.assertFalse(config.should_burn_subtitles("long"))

    def test_none_burns_nothing(self):
        with self._with_mode("none"):
            self.assertFalse(config.should_burn_subtitles("short"))
            self.assertFalse(config.should_burn_subtitles("long"))

    def test_unknown_falls_back_to_all(self):
        with self._with_mode("bogus"):
            self.assertTrue(config.should_burn_subtitles("long"))


class TestValidateFlags(unittest.TestCase):
    def test_valid_flags_no_issues(self):
        # Defaults are valid -> empty issue list.
        importlib.reload(config)
        self.assertEqual(config.validate_flags(), [])

    def test_invalid_flag_reported(self):
        importlib.reload(config)
        original = config.SUBTITLE_TIMING_MODE
        try:
            config.SUBTITLE_TIMING_MODE = "bogus"
            issues = config.validate_flags()
            self.assertTrue(any("SUBTITLE_TIMING_MODE" in i for i in issues))
        finally:
            config.SUBTITLE_TIMING_MODE = original

    def test_logger_warning_called(self):
        importlib.reload(config)
        import logging
        from unittest.mock import MagicMock
        original = config.BACKGROUND_MODE
        try:
            config.BACKGROUND_MODE = "nope"
            mock_logger = MagicMock(spec=logging.Logger)
            config.validate_flags(mock_logger)
            mock_logger.warning.assert_called()
        finally:
            config.BACKGROUND_MODE = original


if __name__ == "__main__":
    unittest.main()
