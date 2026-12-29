import os
import sys
import json
import unittest
import tempfile
from unittest import mock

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

    def _posts_calls(self, net):
        return [p for path, p in net.calls if path == "/api/posts/search"]

    def test_no_probe_without_recorded_outage(self):
        net = ac._get = FakeNet()
        self.assertIsNone(ac.check_recovery())
        self.assertEqual(net.calls, [])

    def test_outage_recorded_then_probed_then_recovered(self):
        net = ac._get = FakeNet(fail_subs=("aaa", "bbb"))
        with self.assertRaises(ac.ArcticOutageError):
            ac.collect_all_arctic()
        net.calls.clear()
        self.assertEqual(ac.check_recovery(), "down")
        self.assertEqual(len(net.calls), 1)
        ac._get = FakeNet()
        self.assertEqual(ac.check_recovery(), "recovered")
        self.assertIsNone(ac.check_recovery())
        self.assertEqual(ac.collect_all_arctic(), 1)

    def test_empty_answer_is_not_a_recovery(self):
        ac.set_state(ac._OUTAGE_KEY, "2026-12-17")
        ac._get = lambda path, params: {"data": []}
        self.assertEqual(ac.check_recovery(), "down")
        self.assertEqual(ac.get_state(ac._OUTAGE_KEY), "2026-12-17")

    def test_empty_first_subreddit_does_not_block_recovery(self):
        ac.set_state(ac._OUTAGE_KEY, "2026-12-17")
        config.ARCTIC_SUBREDDITS = ["bbb", "aaa"]  # bbb never has posts
        net = ac._get = FakeNet()
        self.assertEqual(ac.check_recovery(), "recovered")
        self.assertEqual([p["subreddit"] for p in self._posts_calls(net)], ["bbb", "aaa"])

    def test_refused_request_stays_a_visible_error(self):
        def refuse(path, params):
            raise ac.ArcticFetchError("HTTP 400", outage=False)
        ac._get = refuse
        with self.assertRaises(RuntimeError) as cm:
            ac.collect_all_arctic()
        self.assertNotIsInstance(cm.exception, ac.ArcticOutageError)
        self.assertFalse(ac.get_state(ac._OUTAGE_KEY))
        ac.set_state(ac._OUTAGE_KEY, "2026-12-17")
        with self.assertRaises(ac.ArcticFetchError):
            ac.check_recovery()

    def test_one_subreddit_by_hand_does_not_record_an_outage(self):
        ac._get = FakeNet(fail_subs=("aaa",))
        with self.assertRaises(RuntimeError):
            ac.collect_all_arctic("aaa")
        self.assertFalse(ac.get_state(ac._OUTAGE_KEY))

    def test_successful_collect_clears_the_outage(self):
        ac.set_state(ac._OUTAGE_KEY, "2026-12-17")
        ac._get = FakeNet()
        ac.collect_all_arctic()
        self.assertFalse(ac.get_state(ac._OUTAGE_KEY))

    def test_disabled_source_is_not_probed(self):
        ac.set_state(ac._OUTAGE_KEY, "2026-12-17")
        net = ac._get = FakeNet()
        with mock.patch.object(config, "ARCTIC_ENABLED", False):
            self.assertIsNone(ac.check_recovery())
        self.assertEqual(net.calls, [])

    def test_which_http_errors_count_as_outage(self):
        for code, outage in ((500, True), (503, True), (301, True), (429, True),
                             (400, False), (404, False)):
            err = ac.HTTPError("u", code, "x", {}, None)
            with mock.patch.object(ac, "urlopen", side_effect=err):
                with self.assertRaises(ac.ArcticFetchError) as cm:
                    ac._get("/api/posts/search", {})
            self.assertEqual(cm.exception.outage, outage, code)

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
