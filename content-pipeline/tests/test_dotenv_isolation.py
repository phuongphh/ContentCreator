"""A discoverable .env must not change config under test (sitecustomize.py).

The synthetic .env lives in a temporary directory next to a private copy of
config.py, which is exactly where python-dotenv's find_dotenv() looks. No real
.env is read or written and nothing touches the network.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import sitecustomize  # noqa: E402  (same hook; explicit when PYTHONPATH is unset)

sitecustomize._disable_dotenv()

SYNTHETIC_ENV = {
    "TTS_VOICE_ID_DRAMA": "synthetic_voice",
    "TTS_VOICE_ID_DRAMA_GIRL": "synthetic_girl",
    "TTS_VOICE_SPEED": "9.5",
    "TTS_VOICE_SPEED_DRAMA": "8.5",
    "DRAMA_V3_ENABLED": "1",
    "BG_CLIP_SECONDS": "99",
    "BG_CLIP_COUNT": "77",
    "SUBTITLE_TIMING_MODE": "synthetic_mode",
}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DotenvIsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copy(APP / "config.py", self.root / "config.py")
        (self.root / ".env").write_text(
            "".join(f"{k}={v}\n" for k, v in SYNTHETIC_ENV.items()), encoding="utf-8")
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in list(SYNTHETIC_ENV) + ["CONTENT_DATA_DIR"]:
            os.environ.pop(key, None)

    def test_fixture_is_discoverable_without_isolation(self):
        import dotenv.main
        probe = str(self.root / "config.py")
        scope = {"__file__": probe}
        exec(compile("import dotenv.main as m\nfound = m.find_dotenv()", probe, "exec"), scope)
        self.assertEqual(Path(scope["found"]), self.root / ".env")
        values = dotenv.main.dotenv_values(scope["found"])
        self.assertEqual(values["TTS_VOICE_ID_DRAMA"], "synthetic_voice")

    def test_config_keeps_defaults_despite_conflicting_dotenv(self):
        cfg = _load("config_dotenv_probe", self.root / "config.py")
        self.assertEqual(cfg.TTS_VOICE_ID_DRAMA, "preset_my_duyen")
        self.assertEqual(cfg.TTS_VOICE_ID_DRAMA_GIRL, "Mai Anh")
        self.assertEqual(cfg.TTS_VOICE_SPEED, 1.0)
        self.assertEqual(cfg.TTS_VOICE_SPEED_DRAMA, 1.0)
        self.assertEqual(cfg.BG_CLIP_SECONDS, 6)
        self.assertEqual(cfg.BG_CLIP_COUNT, 6)
        self.assertEqual(cfg.SUBTITLE_TIMING_MODE, "wordcount")
        drama = _load("config_drama_dotenv_probe", APP / "config_drama.py")
        self.assertFalse(drama.DRAMA_V3_ENABLED)
        for key in SYNTHETIC_ENV:
            self.assertNotIn(key, os.environ)

    def test_explicit_environment_values_are_preserved(self):
        os.environ["TTS_VOICE_ID_DRAMA"] = "explicit_voice"
        cfg = _load("config_dotenv_probe_explicit", self.root / "config.py")
        self.assertEqual(cfg.TTS_VOICE_ID_DRAMA, "explicit_voice")


if __name__ == "__main__":
    unittest.main()
