import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.drama_ad_copy import library as lib, worker
from features.drama_ad_copy.generator import GenerationError


class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = lib.connect(Path(tmp.name) / "test.db", init=True)
        self.addCleanup(self.db.close)
        self.d = {
            "drama_id": "Ab",
            "name": "The Storm",
            "description": "A storm breaks out",
            "language": "en",
        }
        self.now = 1798000000

    def test_live_misses_new_and_older_drama_can_all_progress(self):
        lib.upsert(self.db, [dict(self.d, drama_id="old")], self.now - 500)
        lib.upsert(self.db, [dict(self.d, drama_id="hot", priority=3, spend_7d=124)], self.now)
        lib.upsert(self.db, [dict(self.d, drama_id="fresh")], self.now + 5)
        for step, expected in enumerate(["hot", "fresh", "hot", "old"]):
            with self.db:
                lib.put_mark(self.db, "work_cursor", step)
            self.assertEqual(lib.next_job(self.db, self.now + 10)["drama_id"], expected)
        lib.queue_requests(self.db, [("fresh", "en")], self.now + 6)
        self.assertEqual(lib.next_job(self.db, self.now + 10)["drama_id"], "fresh")

    def test_existing_show_spend_baseline(self):
        day = lib.local_day(self.now)
        lib.update_spend(self.db, {day: {"Ab": 7000}})
        lib.upsert(self.db, [self.d], self.now)
        lib.update_spend(self.db, {day: {"Ab": 7999}})
        self.assertEqual(lib.next_job(self.db, self.now)["goal"], 100)
        lib.upsert(self.db, [self.d], self.now + 30)
        lib.update_spend(self.db, {day: {"Ab": 8000}})
        self.assertEqual(lib.next_job(self.db, self.now)["goal"], 110)

    def test_report_correction_keeps_ids_but_does_not_offer_surplus(self):
        from features.drama_ad_copy import sync
        import json

        lib.upsert(self.db, [self.d], self.now)
        day = lib.local_day(self.now)
        lib.update_spend(self.db, {day: {"Ab": 2300}})
        pairs = [{"title": f"A{i}", "body": f"B{i}"} for i in range(120)]
        lib.accept(self.db, lib.next_job(self.db, self.now), {"fb": pairs, "tt": pairs}, self.now)
        rev = 0
        for amount, number in [(2300, 120), (0, 100), (1100, 110)]:
            lib.update_spend(self.db, {day: {"Ab": amount}})
            (row,) = sync.exchange(self.db, {"after": rev, "needs": []})
            self.assertGreater(row[0], rev)
            rev = row[0]
            self.assertEqual(json.loads(row[4]), pairs[:number])
            self.assertEqual(json.loads(row[5]), pairs[:number])
        self.assertIsNone(lib.next_job(self.db, self.now))

    def test_refresh_and_generate(self):
        lib.queue_requests(self.db, [("Ab", "")], self.now)
        with (
            patch(
                "features.drama_ad_copy.catalog.spend", return_value={lib.local_day(self.now): {"Ab": 100}}
            ) as amounts,
            patch("features.drama_ad_copy.catalog.discover", return_value=[self.d]) as discover,
        ):
            worker.refresh(self.db, now=self.now)
            worker.refresh(self.db, now=self.now + 90)
            self.assertEqual(amounts.call_count, 1)
            self.assertEqual(discover.call_count, 2)
            self.assertEqual(discover.call_args_list[0].args[1], [("Ab", "")])
            self.assertEqual(lib.next_job(self.db, self.now)["priority"], 9)
            self.assertEqual(self.db.execute("select count(*) from wants").fetchone()[0], 0)
        with patch(
            "features.drama_ad_copy.generator.generate",
            return_value={"fb": [{"title": "Storm", "body": "A storm breaks out"}]},
        ) as model:
            worker.produce(self.db)
            self.assertEqual(model.call_args.args[1], {"fb": 100, "tt": 100})
            worker.produce(self.db)
            self.assertEqual(model.call_args.args[1], {"fb": 99, "tt": 100})
        with patch(
            "features.drama_ad_copy.generator.generate",
            side_effect=GenerationError("provider_rate_limited", 60, True),
        ):
            self.db.execute("UPDATE dramas SET retry_at=0")
            self.db.commit()
            self.assertEqual(worker.produce(self.db), 60)
            self.assertEqual(self.db.execute("select nf from dramas").fetchone()[0], 1)

    def test_missing_report_does_not_block_metadata_or_cause_tight_poll(self):
        with (
            patch("features.drama_ad_copy.catalog.spend", side_effect=RuntimeError("offline")) as spend,
            patch("features.drama_ad_copy.catalog.discover", return_value=[self.d]),
        ):
            worker.refresh(self.db, now=self.now)
            worker.refresh(self.db, now=self.now + 60)
            self.assertEqual(spend.call_count, 1)
            self.assertIsNotNone(lib.next_job(self.db, self.now))
