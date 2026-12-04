"""Tests for claude_compat: request and reply shape per Claude model (5.5 migration)."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import claude_compat


def _block(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


class TestRequestOptions(unittest.TestCase):
    def test_thinking_is_turned_off_the_way_each_model_accepts(self):
        cases = {
            "claude-sonnet-5-5": {"extra_body": {"thinking": {"type": "between_tools"}}},
            "claude-haiku-5-5": {"extra_body": {"thinking": {"type": "disabled"}}},
            "claude-sonnet-5": {"extra_body": {"thinking": {"type": "disabled"}}},
            "claude-opus-5": {"extra_body": {"thinking": {"type": "disabled"}}},
            # Opus 5.5 cannot turn thinking off; 4.5 never thinks unless asked.
            "claude-opus-5-5": {},
            "claude-sonnet-4-5": {},
            "claude-haiku-4-5": {},
            "claude-sonnet-4-5-20250929": {},
            "not-a-claude-id": {},
            "": {},
        }
        for model, expected in cases.items():
            with self.subTest(model=model):
                self.assertEqual(claude_compat.request_options(model), expected)

    def test_prefill_only_before_5x(self):
        self.assertTrue(claude_compat.supports_prefill("claude-sonnet-4-5"))
        self.assertTrue(claude_compat.supports_prefill("claude-haiku-4-5-20251001"))
        for model in ("claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5", "unknown"):
            with self.subTest(model=model):
                self.assertFalse(claude_compat.supports_prefill(model))


class TestReplyText(unittest.TestCase):
    def test_skips_thinking_blocks_wherever_they_are(self):
        message = SimpleNamespace(content=[
            _block("thinking", thinking="", signature="sig"),
            _block("text", text=' {"score": 7} '),
        ])
        self.assertEqual(claude_compat.reply_text(message), '{"score": 7}')

    def test_joins_text_blocks_and_ignores_other_types(self):
        message = SimpleNamespace(content=[
            _block("text", text="part one "), _block("redacted_thinking", data="x"),
            _block("text", text="part two"),
        ])
        self.assertEqual(claude_compat.reply_text(message), "part one part two")

    def test_no_text_is_an_empty_string_not_an_error(self):
        # A reply cut at max_tokens after a thinking block has no text block.
        for content in ([], None, [_block("thinking", thinking="", signature="s")]):
            with self.subTest(content=content):
                self.assertEqual(claude_compat.reply_text(SimpleNamespace(content=content)), "")

    def test_test_doubles_without_a_type_still_read(self):
        message = MagicMock()
        message.content = [MagicMock(text="hello")]
        self.assertEqual(claude_compat.reply_text(message), "hello")


if __name__ == "__main__":
    unittest.main()
