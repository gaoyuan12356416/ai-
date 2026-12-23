"""On-disk CPU upgrade, staged release, and Hong Kong incremental replay."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.drama_ad_copy import library as lib, sync, worker
from features.drama_ad_copy.generator import GenerationError


def pairs(n, start=0, label="new"):
    return [{"title": f"{label} t{i}", "body": f"{label} b{i}"} for i in range(start, start + n)]


class RotationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "cpu.db"
        self.db = lib.connect(self.path, init=True)
        self.addCleanup(self.db.close)
        self.hk = sync.local(Path(tmp.name) / "hk.db")
        self.addCleanup(self.hk.close)
        self.now = 1798000000
        self.day = lib.local_day(self.now)
        self.add("D")

    def add(self, cid, **kwargs):
        lib.upsert(
            self.db,
            [dict(drama_id=cid, language="en", name=cid, description="Old drama", **kwargs)],
            self.now,
        )

    def row(self, cid="D"):
        return self.db.execute("SELECT * FROM dramas WHERE drama_id=?", (cid,)).fetchone()

    def pull(self):
        return sync.pull(self.hk, lambda req: sync.exchange(self.db, req))

    def visible(self, platform, cid="D"):
        return json.loads(
            self.hk.execute(f"SELECT {platform} FROM local_pool WHERE drama_id=?", (cid,)).fetchone()[0]
        )

    def test_partial_release_failure_restart_and_reversible_revisions(self):
        old = pairs(100, label="old")
        lib.accept(self.db, self.row(), {"fb": old, "tt": old}, self.now)
        self.assertEqual(self.pull(), 1)
        self.assertIsNone(lib.next_job(self.db, self.now))
        rev = self.row()["rev"]
        self.assertEqual(lib.prepare_rotation(self.db), 2)
        self.assertIsNotNone(lib.next_job(self.db, self.now))
        batch = {"fb": pairs(80), "tt": pairs(15)}
        self.assertEqual(worker.import_pairs(self.db, "D", "EN", batch), 95)
        self.assertEqual(worker.import_pairs(self.db, "D", "en", batch), 0)
        self.assertEqual(self.row()["failures"], 0)
        self.assertEqual(self.row()["rev"], rev)
        self.assertEqual(self.pull(), 0)
        self.assertEqual(self.visible("fb"), old)
        self.assertEqual(self.visible("tt"), old)

        with patch(
            "features.drama_ad_copy.generator.generate", side_effect=GenerationError("no_valid_ad_copy", 120)
        ) as generate:
            worker.produce(self.db)
            self.assertEqual(generate.call_args.args[1], {"fb": 20, "tt": 85})
            self.assertEqual(generate.call_args.args[2]["fb"][0]["title"], "new t0")
        self.assertEqual(self.row()["failures"], 1)
        self.assertEqual(self.pull(), 0)
        reopened = lib.connect(self.path, init=True)
        self.addCleanup(reopened.close)
        self.assertEqual(lib.prepare_rotation(reopened), 0)
        self.assertEqual(worker.import_pairs(reopened, "D", "en", {"fb": pairs(20, 80)}), 20)
        self.assertGreater(self.row()["rev"], rev)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(len(self.visible("fb")), 100)
        self.assertTrue(all(p["edition"] == 2 for p in self.visible("fb")))
        self.assertEqual(self.visible("tt"), old)
        self.assertEqual(self.row()["failures"], 0)
        with patch("features.drama_ad_copy.generator.generate", return_value={"tt": pairs(85, 15)}) as gen:
            worker.produce(self.db)
            self.assertEqual(gen.call_args.args[1], {"fb": 0, "tt": 85})
        self.assertIsNone(lib.next_job(self.db, self.now))
        self.assertEqual(self.pull(), 1)
        self.assertTrue(all(p["edition"] == 2 for p in self.visible("tt")))

        # A genuine paid top-up while on v2 must survive a rollback and resume.
        lib.update_spend(self.db, {self.day: {"D": 1000}})
        topup = {"fb": pairs(10, 100), "tt": pairs(10, 100)}
        self.assertEqual(worker.import_pairs(self.db, "D", "en", topup), 20)
        self.assertEqual(self.pull(), 1)
        rev = self.row()["rev"]
        new = self.visible("fb")
        self.assertEqual(len(new), 110)
        self.assertEqual(lib.rollback_rotation(self.db), 2)
        self.assertGreater(self.row()["rev"], rev)
        self.assertEqual(self.row()["goal"], 110)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.visible("fb"), old)
        self.assertEqual(self.visible("tt"), old)
        self.assertEqual(lib.rollback_rotation(self.db), 0)
        self.assertEqual(self.pull(), 0)
        with patch("features.drama_ad_copy.generator.generate") as gen:
            worker.produce(self.db)
            gen.assert_not_called()
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.visible("fb"), new)

    def test_new_and_empty_sides_are_not_rotation_targets(self):
        old = pairs(3, label="old")
        lib.accept(self.db, self.row(), {"tt": old}, self.now)
        self.add("new")
        v2 = [dict(p, edition=2) for p in pairs(2)]
        lib.accept(self.db, self.row("new"), {"fb": v2}, self.now)
        self.assertEqual(lib.prepare_rotation(self.db), 1)
        worker.import_pairs(self.db, "D", "en", {"fb": pairs(1), "tt": pairs(3)})
        self.assertEqual(self.pull(), 2)
        self.assertEqual(self.visible("fb"), v2[:1])
        self.assertEqual(self.visible("tt")[0]["edition"], 2)
        self.assertEqual(lib.rollback_rotation(self.db), 1)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.visible("tt"), old)
        self.assertEqual(self.visible("fb"), v2[:1])
        self.assertEqual(self.visible("fb", "new"), v2)

    def test_report_reduction_hides_surplus_and_reactivates_same_pairs(self):
        lib.update_spend(self.db, {self.day: {"D": 2000}})
        old = pairs(120, label="old")
        lib.accept(self.db, self.row(), {"fb": old, "tt": old}, self.now)
        worker.import_pairs(self.db, "D", "en", {"fb": pairs(110), "tt": pairs(110)})
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.visible("fb"), old)
        lib.update_spend(self.db, {self.day: {"D": 0}})
        with patch("features.drama_ad_copy.generator.generate") as gen:
            worker.produce(self.db)
            gen.assert_not_called()
        self.assertEqual(self.pull(), 1)
        self.assertEqual(len(self.visible("tt")), 100)
        self.assertEqual(self.row()["nt"], 110)
        lib.update_spend(self.db, {self.day: {"D": 1000}})
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.visible("fb")[-1], dict(pairs(1, 109)[0], edition=2))

    def test_import_checks_exact_target_and_rejects_incomplete_pairs(self):
        with self.assertRaises(ValueError):
            worker.import_pairs(self.db, "d", "en", {"fb": pairs(1)})
        with self.assertRaises(ValueError):
            worker.import_pairs(self.db, "D", "es", {"tt": pairs(1)})
        with self.assertRaises(ValueError):
            worker.import_pairs(self.db, "D", "en", {"tt": [{"title": "no body"}]})
        self.assertEqual(self.row()["nt"], 0)

    def test_new_paid_and_legacy_all_progress_even_if_misses_continue(self):
        old = pairs(100, label="old")
        lib.accept(self.db, self.row(), {"fb": old, "tt": old}, self.now)
        lib.prepare_rotation(self.db)
        self.add("paid")
        lib.update_spend(self.db, {self.day: {"paid": 1000}})
        self.add("requested", priority=9)
        lib.upsert(
            self.db, [dict(drama_id="fresh", language="en", name="F", description="New drama")], self.now + 20
        )
        jobs = []
        for i in range(8):
            with self.db:
                lib.put_mark(self.db, "work_cursor", i)
            jobs.append(lib.next_job(self.db, self.now + 30)["drama_id"])
        self.assertEqual(jobs.count("requested"), 4)
        self.assertTrue({"fresh", "paid", "D"}.issubset(jobs))


if __name__ == "__main__":
    unittest.main()
