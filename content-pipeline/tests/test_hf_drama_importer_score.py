"""Story 1 tests: source_score, score threshold, real comments, max_scan."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import collectors.hf_drama_importer as hf
import storage.database as db
import storage.migrate as migrate
import storage.pipeline_state as ps
import storage.stories as stories

COLS = ("id", "title", "text", "verdict", "comment1", "comment2", "score")


def _page(rows, columns=COLS, total=None):
    return {
        "features": [{"feature_idx": i, "name": c} for i, c in enumerate(columns)],
        "rows": [{"row_idx": i, "row": r, "truncated_cells": []} for i, r in enumerate(rows)],
        "num_rows_total": total if total is not None else len(rows),
    }


def _row(i, score, **kw):
    r = {"id": f"r{i}", "title": f"t{i}", "text": f"story body number {i} " * 5,
         "verdict": "NTA", "comment1": "c1 " + "x" * 60, "comment2": "c2 " + "y" * 60,
         "score": score}
    r.update(kw)
    return r


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patch = patch.object(db.config, "DB_PATH", os.path.join(self.tmp, "t.db"))
        self._patch.start()
        db.init_db()
        migrate.migrate_up()

    def tearDown(self):
        self._patch.stop()

    def _all(self):
        conn = db.get_connection()
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM stories ORDER BY id")]
        finally:
            conn.close()


class TestScoreFilter(_Base):
    def test_threshold_and_enrichment(self):
        rows = [_row(1, 999), _row(2, 1000)]
        with patch.object(hf, "_fetch_rows", return_value=_page(rows)):
            n = hf.import_dataset(dataset="o/ds", limit=10)
        self.assertEqual(n, 1)
        got = self._all()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["source_score"], 1000)
        story = stories.get_story(got[0]["id"])
        self.assertEqual(story["metadata"]["verdict"], "nta")
        self.assertEqual(len(story["metadata"]["top_comments"]), 2)
        self.assertIn("TOP COMMENTS FROM REDDIT", story["raw_content"])

    def test_no_score_column_unchanged(self):
        cols = ("id", "title", "text")
        rows = [{"id": "a", "title": "t", "text": "body of story " * 5}]
        with patch.object(hf, "_fetch_rows", return_value=_page(rows, cols)):
            n = hf.import_dataset(dataset="o/ds", limit=10)
        self.assertEqual(n, 1)
        self.assertIsNone(self._all()[0]["source_score"])


class TestDailyScan(_Base):
    def _key(self):
        return "hf_cursor:o/ds:default:train"

    def _fetch(self, rows):
        total = len(rows)

        def fake(dataset, cfg, split, offset, length):
            return _page(rows[offset:offset + length], total=total)
        return fake

    def test_limit_stops_after_second_passing_row(self):
        rows = [_row(i, 5) for i in range(30)]
        for i in (4, 9, 20):
            rows[i] = _row(i, 2000)
        with patch.object(hf, "_fetch_rows", side_effect=self._fetch(rows)):
            n = hf.import_daily(dataset="o/ds", limit=2)
        self.assertEqual(n, 2)
        self.assertEqual(ps.get_int(self._key()), 10)

    def test_max_scan_no_passing_rows(self):
        rows = [_row(i, 5) for i in range(30)]
        with patch.object(hf.config, "HF_DAILY_SCAN_LIMIT", 10), \
             patch.object(hf, "_fetch_rows", side_effect=self._fetch(rows)):
            n = hf.import_daily(dataset="o/ds", limit=2)
        self.assertEqual(n, 0)
        self.assertEqual(ps.get_int(self._key()), 10)


class TestParity(_Base):
    def test_api_and_csv_same_result(self):
        import csv
        rows = [_row(1, 999), _row(2, 1500), _row(3, 3000)]
        path = os.path.join(self.tmp, "d.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(COLS))
            w.writeheader()
            for r in rows:
                w.writerow(r)
        with patch.object(hf, "_fetch_rows", return_value=_page(rows)):
            api = hf._paginate_import("o/ds", "default", "train", 0, 10)
        api_ids = [s["source_id"] for s in self._all()]
        for s in self._all():
            pass
        # fresh DB for CSV run
        self.tearDown()
        self.setUp()
        with patch.object(hf, "_ensure_csv_cached", return_value=path):
            csv_res = hf._paginate_import_csv("o/ds", "train", 0, 10)
        self.assertEqual(api, csv_res)
        self.assertEqual(api_ids, [s["source_id"] for s in self._all()])


if __name__ == "__main__":
    unittest.main()
