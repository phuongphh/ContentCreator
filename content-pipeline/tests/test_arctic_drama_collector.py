import os
import sys
import json
import unittest
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
from storage import database
from storage.migrate import migrate_up
from storage.stories import get_story
from storage.database import get_connection
from storage.pipeline_state import get_int
from collectors import arctic_drama_collector as ac

BASE = int(__import__("time").time()) - 40 * 86400
GOOD_BODY = "story text " * 130  # ~1500 chars


def _post(pid, score, body, ts, over18=False):
    return {"id": pid, "title": f"T{pid}", "selftext": body, "score": score,
            "created_utc": ts, "num_comments": 5, "over_18": over18}


def _comments():
    def mk(i, s, body, parent="t3_p4"):
        return {"id": f"c{i}", "score": s, "body": body, "parent_id": parent}

    def long(n):
        return ("comment " * 10) + str(n)
    return [mk(1, 10, long(1)), mk(2, 50, long(2)), mk(3, 30, long(3)),
            mk(4, 40, long(4)), mk(5, 99, long(5), parent="t1_x"),
            mk(6, 80, "[deleted]"), mk(7, 70, "short")]


class FakeNet:
    def __init__(self, fail_subs=()):
        self.calls = []
        self.fail_subs = fail_subs

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if path == "/api/posts/search":
            sub = params["subreddit"]
            if sub in self.fail_subs:
                raise ac.ArcticFetchError("503")
            if sub == "bbb":
                return {"data": []}
            after = int(params["after"])
            posts = [
                _post("p1", 3000, GOOD_BODY, BASE + 1, over18=True),
                _post("p2", 3000, "[removed]", BASE + 2),
                _post("p3", 500, GOOD_BODY, BASE + 3),
                _post("p4", 2000, GOOD_BODY + " unique4", BASE + 4),
            ]
            return {"data": [p for p in posts if p["created_utc"] > after]}
        if path == "/api/comments/search":
            return {"data": _comments()}
        raise AssertionError(path)


class ArcticTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = (config.DB_PATH, config.ARCTIC_SUBREDDITS,
                     config.ARCTIC_START_DATE, ac._get)
        config.DB_PATH = os.path.join(self._tmp.name, "t.db")
        config.ARCTIC_SUBREDDITS = ["aaa", "bbb"]
        config.ARCTIC_START_DATE = "2025-01-01"
        database.init_db()
        migrate_up()

    def tearDown(self):
        (config.DB_PATH, config.ARCTIC_SUBREDDITS,
         config.ARCTIC_START_DATE, ac._get) = self._old
        self._tmp.cleanup()

    def test_only_qualifying_post_imported(self):
        ac._get = FakeNet()
        self.assertEqual(ac.collect_all_arctic(), 1)
        conn = get_connection()
        row = conn.execute(
            "SELECT id FROM stories WHERE source_id = 'reddit_p4'").fetchone()
        conn.close()
        story = get_story(row["id"])
        self.assertEqual(story["source_score"], 2000)
        self.assertEqual(story["metadata"]["subreddit"], "aaa")
        top = story["metadata"]["top_comments"]
        self.assertEqual([c[-1] for c in top], ["2", "4", "3"])

    def test_cursor_prevents_rescan(self):
        net = FakeNet()
        ac._get = net
        ac.collect_all_arctic()
        self.assertEqual(get_int("arctic_cursor:aaa", 0), BASE + 4)
        net.calls.clear()
        self.assertEqual(ac.collect_all_arctic(), 0)
        afters = [int(p["after"]) for path, p in net.calls
                  if path == "/api/posts/search" and p["subreddit"] == "aaa"]
        self.assertTrue(afters and all(a >= BASE + 4 for a in afters))

    def test_failure_isolated(self):
        ac._get = FakeNet(fail_subs=("aaa",))
        start = ac._start_epoch()
        self.assertEqual(ac.collect_all_arctic(), 0)
        self.assertEqual(get_int("arctic_cursor:aaa", start), start)

    def test_all_fail_raises(self):
        ac._get = FakeNet(fail_subs=("aaa", "bbb"))
        with self.assertRaises(RuntimeError):
            ac.collect_all_arctic()

    def _gsheet(self, status, url_id):
        conn = get_connection()
        cur = conn.execute(
            "INSERT INTO stories (source, source_id, raw_content, track, metadata, status) "
            "VALUES ('gsheet', ?, 'x', 'drama', ?, ?)",
            (f"gs_{url_id}",
             json.dumps({"url": f"https://www.reddit.com/r/x/comments/{url_id}/t/"}),
             status))
        conn.commit()
        sid = cur.lastrowid
        conn.close()
        return sid

    def test_enrich(self):
        hi, lo = self._gsheet("parked", "hi1"), self._gsheet("parked", "lo1")
        ac._get = lambda path, params: {"data": [
            {"id": "hi1", "score": 1500}, {"id": "lo1", "score": 50}]}
        ac.enrich_gsheet_scores(apply=False)
        self.assertEqual(get_story(hi)["status"], "parked")
        ac.enrich_gsheet_scores(apply=True)
        s_hi, s_lo = get_story(hi), get_story(lo)
        self.assertEqual(s_hi["status"], "pending")
        self.assertEqual(s_hi["source_score"], 1500)
        self.assertIsNone(s_hi["rubric_score"])
        self.assertIsNone(s_hi["rewritten_content"])
        self.assertEqual(s_lo["status"], "parked")
        self.assertEqual(s_lo["source_score"], 50)


if __name__ == "__main__":
    unittest.main()
