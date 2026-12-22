"""Model prices live only in analytics/pricing.py (AGENTS.md rule 7).

PR #248 wrote its own Haiku price, ten times the real one, into config_drama.py;
the first scene then used up the whole clip-scoring budget.
"""
from __future__ import annotations

import io
import re
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRICE_TABLE = "analytics/pricing.py"

PRICE_NAME = re.compile(r"PRICE_\w*(IN|OUT|TOK)|(PER|USD)_?M?TOK", re.I)
PER_MILLION = re.compile(r"1_?000_?000(\.0)?|1e6", re.I)
TOKENS = re.compile(r"tok(en)?s?(_|\b)", re.I)


def own_prices(source: str) -> list[int]:
    """Lines whose code (comments aside) states or applies a model price."""
    lines: dict[int, list[str]] = {}
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in (tokenize.NAME, tokenize.NUMBER, tokenize.OP):
            lines.setdefault(tok.start[0], []).append(tok.string)
    found = []
    for number, words in lines.items():
        names = [w for w in words if w.isidentifier()]
        if any(PRICE_NAME.search(n) for n in names) or (
                any(PER_MILLION.fullmatch(w) for w in words) and any(TOKENS.search(n) for n in names)):
            found.append(number)
    return found


class TestModelPrices(unittest.TestCase):
    def test_only_the_price_table_holds_prices(self):
        found = []
        for path in sorted(ROOT.rglob("*.py")):
            name = path.relative_to(ROOT).as_posix()
            if name == PRICE_TABLE or name.startswith("tests/") or "site-packages" in name:
                continue
            found += [f"{name}:{line}" for line in own_prices(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "Use analytics.pricing.cost_usd(model, input_tokens, output_tokens) "
                                    "instead of writing a model price here")

    def test_what_pr_248_wrote_is_caught(self):
        for line in (
            'DRAMA_BG_VIDEO_PRICE_IN_PER_MTOK = float(os.getenv("X", "1.0"))',
            "cost = (input_tokens * 1.0 + output_tokens * 5.0) / 1_000_000",
            "cost = usage.output_tokens * 5 / 1e6",
        ):
            self.assertEqual(own_prices(line + "\n"), [1], line)

    def test_ordinary_code_is_not(self):
        for line in (
            "TOKENS_PER_IMAGE = 350  # prices come from analytics/pricing.py",
            "views = count / 1_000_000",
            "price_note = summary['unpriced_models']",
        ):
            self.assertEqual(own_prices(line + "\n"), [], line)


if __name__ == "__main__":
    unittest.main()
