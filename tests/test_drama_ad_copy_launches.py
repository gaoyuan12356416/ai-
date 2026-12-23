"""Exercise launch timing independently of the discovery and reporting clocks."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.drama_ad_copy import catalog as c
from features.drama_ad_copy import library as lib
from features.drama_ad_copy import worker

NOW = 1798019400


def drama(cid, **kw):
    return dict(
        {"drama_id": cid, "language": "en", "description": "He kept a secret.", "name": "The secret"}, **kw
    )


def batch(n):
    return [{"title": f"End {i}", "body": f"Story {i}"} for i in range(n)]


class LaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = lib.connect(Path(tmp.name) / "pool", init=True)
        self.addCleanup(self.db.close)

    def find(self, cid):
        return self.db.execute("SELECT * FROM dramas WHERE drama_id=?", (cid,)).fetchone()

    @patch.object(c, "_query")
    def test_schedule_fallback_old_admission_and_platform_duplicates(self, query):
        old = NOW - 120 * lib.DAY
        query.return_value = [
            ["one", 3, NOW - 90, 0, old],
            ["one", 3, NOW - 100, 0, old],
            ["one", 2, NOW + 80, 0, old],
            ["wk", 3, NOW - 7 * lib.DAY, 0, old],
            ["outside", 3, NOW - 7 * lib.DAY - 1, 0, old],
            ["future", 2, NOW + lib.DAY, 0, old],
            ["next", 1, 0, NOW + 5, old],
            ["delay", 2, NOW - 5, 0, old],
            ["clock", 2, 0, NOW, old],
            ["delayed_schedule", 2, NOW - lib.DAY, NOW - 20, old],
            ["too_old", 2, NOW - lib.LAUNCH_MARGIN - 1, 0, old],
            ["late", 2, NOW + lib.DAY + 1, 0, old],
            ["new", 1, None, None, NOW],
            ["Off", 1, 0, 0, old],
        ]
        rows = c.launch_window(NOW)
        self.assertEqual(
            rows,
            {
                "one": (0, NOW - 100, 0),
                "wk": (0, NOW - 7 * lib.DAY, 0),
                "future": (0, 0, NOW + lib.DAY),
                "next": (0, 0, NOW + 5),
                "delay": (0, 0, NOW - 5),
                "clock": (0, 0, NOW),
                "delayed_schedule": (0, 0, NOW - 20),
                "new": (NOW, 0, 0),
            },
        )
        self.assertIn("app_id=1479", query.call_args.args[0])
        self.assertIn("scheduled_publish_time BETWEEN", query.call_args.args[0])

    def test_repeated_scan_fetches_missing_facts_only(self):
        lib.upsert(self.db, [drama("old"), drama("missing", description="")], NOW - 100)
        original = self.find("old")
        window = {"old": (0, NOW, 0), "missing": (0, NOW, 0), "new": (0, 0, NOW + 5)}
        with (
            patch.object(c, "launch_window", return_value=window),
            patch.object(c, "launch_details", return_value=[drama("new"), drama("missing")]) as details,
        ):
            self.assertEqual(worker.scan_launches(self.db, now=NOW), 2)
            self.assertEqual(worker.scan_launches(self.db, now=NOW + 300), 0)
            details.assert_called_once_with({"new", "missing"}, NOW)
        self.assertEqual(self.find("old")["rev"], original["rev"])
        self.assertEqual(self.find("old")["added"], original["added"])
        with (
            patch.object(c, "launch_window", side_effect=RuntimeError("busy")),
            self.assertRaises(RuntimeError),
        ):
            worker.scan_launches(self.db, now=NOW + 600)
        self.assertEqual(lib.mark(self.db, "launch_scan"), NOW + 300)
        self.assertEqual(self.db.execute("select count(*) from launches").fetchone()[0], 3)

    def test_current_clocks_do_not_require_nonempty_ad_history(self):
        lib.upsert(
            self.db,
            [
                drama("hot", priority=3, spend_7d=2000),
                drama("fresh", created=NOW),
                drama("first"),
                drama("later"),
                drama("near"),
                drama("stale"),
            ],
            NOW,
        )
        lib.record_launches(
            self.db,
            {
                "near": (0, 0, NOW + 1000),
                "later": (0, 0, NOW + 2000),
                "first": (0, NOW - 1000, 0),
                "stale": (0, NOW - 2000, 0),
            },
            NOW,
        )
        for slot, expected in [(0, "first"), (1, "near"), (3, "fresh"), (5, "hot")]:
            self.assertEqual(lib.starter_jobs(self.db, NOW, slot)[0]["drama_id"], expected)
        lib.queue_requests(self.db, [("later", "")], NOW)
        self.assertEqual(lib.starter_jobs(self.db, NOW, 0)[0]["drama_id"], "later")
        lib.record_launches(self.db, {}, NOW + 1)
        self.assertEqual({r[0] for r in self.db.execute("select drama_id from launches")}, {"fresh"})

    def test_missing_channel_near_launch_preempts_topups_and_partial_jobs(self):
        lib.upsert(self.db, [drama(k) for k in ("full", "empty", "partial", "half", "older")], NOW)
        lib.accept(self.db, self.find("full"), {"fb": batch(10), "tt": batch(10)}, NOW)
        lib.accept(self.db, self.find("half"), {"fb": batch(7)}, NOW)
        lib.accept(self.db, self.find("partial"), {"fb": batch(4), "tt": batch(8)}, NOW)
        lib.record_launches(
            self.db,
            {
                "empty": (0, 0, NOW + 30),
                "half": (0, NOW - 60, 0),
                "partial": (0, 0, NOW + 10),
                "older": (0, NOW - 3600, 0),
            },
            NOW,
        )
        for slot in range(8):
            lib.put_mark(self.db, "work_cursor", slot)
            jobs, starter = lib.plan_batch(self.db, NOW)
            self.assertTrue(starter)
            self.assertEqual({r["drama_id"] for r in jobs[:2]}, {"empty", "half"})
        lib.put_mark(self.db, "work_cursor", 2)
        self.db.commit()
        self.assertTrue(lib.plan_batch(self.db, NOW + 300)[1])
        self.assertFalse(lib.plan_batch(self.db, NOW + lib.LAUNCH_MARGIN + 31)[1])
        lib.accept(self.db, self.find("half"), {"tt": batch(1)}, NOW)
        lib.accept(self.db, self.find("empty"), {}, NOW)
        self.assertFalse(lib.plan_batch(self.db, NOW + 1)[1])  # preserve retry backoff
        self.assertTrue(lib.plan_batch(self.db, NOW + 65)[1])
        lib.queue_requests(self.db, [("older", "")], NOW)
        self.assertEqual(lib.plan_batch(self.db, NOW + 65)[0][0]["drama_id"], "older")

    def test_ten_per_channel_then_fill_without_changing_spend_goal(self):
        lib.upsert(self.db, [drama("A")], NOW)
        lib.accept(self.db, self.find("A"), {"fb": batch(10), "tt": batch(4)}, NOW)
        with patch("features.drama_ad_copy.generator.generate", return_value={"tt": batch(10)[4:]}) as gen:
            worker.produce(self.db)
            self.assertEqual(gen.call_args.args[1], {"fb": 0, "tt": 6})
        self.assertEqual(self.find("A")["goal"], 100)
        lib.update_spend(self.db, {lib.local_day(NOW): {"A": 1000}})
        with patch(
            "features.drama_ad_copy.generator.generate",
            return_value={"fb": batch(110)[10:], "tt": batch(110)[10:]},
        ) as gen:
            worker.produce(self.db)
            self.assertEqual(gen.call_args.args[1], {"fb": 100, "tt": 100})
        row = self.find("A")
        self.assertEqual((row["goal"], row["nf"], row["nt"]), (110, 110, 110))
        self.assertEqual(json.loads(row["fb"])[0], batch(1)[0])

    def test_partial_multishow_success_and_short_sides(self):
        lib.upsert(self.db, [drama("A"), drama("B")], NOW)
        with patch(
            "features.drama_ad_copy.generator.generate_starters",
            return_value=[{"fb": batch(10), "tt": batch(10)}, {}],
        ) as gen:
            worker.produce(self.db)
        self.assertEqual([e[1] for e in gen.call_args.args[0]], [{"fb": 10, "tt": 10}] * 2)
        self.assertEqual(self.find("A")["nf"], 10)
        self.assertEqual(self.find("B")["failures"], 1)
        self.assertEqual(self.find("B")["nf"], 0)
        self.assertEqual(self.find("A")["failures"], 0)
