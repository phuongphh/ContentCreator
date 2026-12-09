import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

import config
from processors import drama_scorer
from processors.drama_scorer import _trim_middle, _validate_v2


def _resp(scores, safe=1, loc=1, category="gia_dinh"):
    keys = ("hook", "stakes", "escalation", "twist", "payoff", "emotion", "comment_bait")
    return {
        "scores": dict(zip(keys, scores)), "safe": safe, "localizable": loc,
        "category": category, "format_hint": "narrative", "parts": 1,
        "skeleton": {"beats": ["a"], "protagonist": "p"}, "reason": "r",
    }


def test_quality_computed_server_side():
    r = _validate_v2(_resp([8, 8, 7, 7, 8, 8, 7]))
    assert r["quality_score"] == 76
    assert round(r["quality_score"] * 6 / 100) == 5
    assert _validate_v2(_resp([5, 5, 5, 5, 3, 5, 5]))["quality_score"] == 47


def test_missing_or_out_of_range_raises():
    bad = _resp([8, 8, 7, 7, 8, 8, 7])
    del bad["scores"]["payoff"]
    with pytest.raises(ValueError):
        _validate_v2(bad)
    with pytest.raises(ValueError):
        _validate_v2(_resp([11, 8, 7, 7, 8, 8, 7]))


def test_unknown_category_falls_back():
    r = _validate_v2(_resp([8, 8, 7, 7, 8, 8, 7], category="zzz"))
    assert r["category"] == "khac"


def test_trim_middle_keeps_head_and_tail():
    text = "H" * 15000 + "M" * 10000 + "T" * 5000
    out = _trim_middle(text, 12000)
    assert out.startswith("H" * 8000)
    assert "\n[...]\n" in out
    assert out.endswith("T" * 4000)
    assert len(out) < 12100
    assert _trim_middle("short", 12000) == "short"
