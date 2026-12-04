"""Tests for env-backed Claude model tiers in config."""
from __future__ import annotations

import importlib
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config

_KEYS = ("HAIKU_MODEL", "SONNET_MODEL", "OPUS_MODEL")


class TestModelTiers(unittest.TestCase):
    def _reload(self, **env):
        saved = {k: os.environ.get(k) for k in _KEYS}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            with patch("dotenv.load_dotenv", lambda *a, **kw: False):
                importlib.reload(config)

        self.addCleanup(restore)
        for k in _KEYS:
            os.environ.pop(k, None)
        os.environ.update(env)
        with patch("dotenv.load_dotenv", lambda *a, **kw: False):
            importlib.reload(config)

    def test_defaults(self):
        self._reload()
        self.assertEqual(config.HAIKU_MODEL, "claude-haiku-5-5")
        self.assertEqual(config.SONNET_MODEL, "claude-sonnet-5-5")
        self.assertEqual(config.OPUS_MODEL, "claude-opus-5-5")

    def test_env_override(self):
        self._reload(HAIKU_MODEL="claude-haiku-9", SONNET_MODEL="claude-sonnet-9",
                     OPUS_MODEL="claude-opus-9")
        self.assertEqual(config.HAIKU_MODEL, "claude-haiku-9")
        self.assertEqual(config.SONNET_MODEL, "claude-sonnet-9")
        self.assertEqual(config.OPUS_MODEL, "claude-opus-9")

    def test_blank_and_garbage_fall_back(self):
        self._reload(HAIKU_MODEL="  ", SONNET_MODEL="gpt-4", OPUS_MODEL="")
        self.assertEqual(config.HAIKU_MODEL, "claude-haiku-5-5")
        self.assertEqual(config.SONNET_MODEL, "claude-sonnet-5-5")
        self.assertEqual(config.OPUS_MODEL, "claude-opus-5-5")


if __name__ == "__main__":
    unittest.main()
