"""CPU library and HK pull protocol with independent on-disk SQLite databases."""
from datetime import datetime
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from features.drama_ad_copy import api, library, sync


NOW = int(datetime.fromisoformat("2026-12-23T00:01:00+08:00").timestamp())


def drama(key="D", **values):
    return dict({"drama_id": key, "language": "en", "name": "The Crown",
                 "description": "The queen returns from exile."}, **values)


def pairs(count):
    return [{"title": f"Title {i}", "body": f"Story {i}"} for i in range(count)]


class CopyInventory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "hk" / "local.db"
        self.hk = sync.local(self.path)
        self.addCleanup(self.hk.close)
        self.cpu = library.connect(Path(temp.name) / "cpu" / "library.db", init=True)
        self.addCleanup(self.cpu.close)

    def lookup(self, key="D"):
        return self.cpu.execute("SELECT * FROM dramas WHERE drama_id=?", (key,)).fetchone()

    def pull(self):
        def local_rpc(command, *, input, timeout):
            self.assertEqual(command[-1], "drama-ad-copies")
            data = sync.exchange(self.cpu, json.loads(input))
            return gzip.compress(library.encode(data).encode())
        with patch.object(sync.subprocess, "check_output", side_effect=local_rpc):
            return sync.pull(self.hk)

    def test_decomposed_hangul_name_survives_missing_copy_on_both_channels(self):
        source = "AI\u1102\u1161\u110b\u1174\u1107\u1169\u1109\u1173"
        library.upsert(self.cpu, [drama(name=source, language="ko")], NOW)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.lookup()["name"], source)
        for platform in ("fb", "tt"):
            request = {"product_id": 1479, "platform": platform, "items": [{"content_id": "D"}]}
            status, body = api.select(json.dumps(request).encode(), self.path)
            self.assertEqual(status, 200)
            row = body["results"][0]
            self.assertEqual((row["source"], row["title"]), ("template", "AI나의보스"))

    def test_dollar_thresholds_time_zone_replays_and_late_reports(self):
        self.assertEqual(library.local_day(NOW), "2026-12-23")
        library.upsert(self.cpu, [drama(), drama("d")], NOW)
        reports = {"2026-12-22": {"D": 40000}, "2026-12-23": {"D": 999.99}}
        for _ in range(2):
            library.update_spend(self.cpu, reports)
            self.assertEqual(self.lookup()["goal"], 100)
        for _ in range(2):
            library.update_spend(self.cpu, {"2026-12-24": {"D": 0.01}})
            self.assertEqual(self.lookup()["goal"], 110)
        for dollars, per_platform in [(3200, 130), (10000, 200), (40000, 500), (90000, 500)]:
            library.update_spend(self.cpu, {"2026-12-23": {"D": dollars}})
            self.assertEqual(self.lookup()["goal"], per_platform)
            self.assertEqual(self.lookup("d")["goal"], 100)
        library.update_spend(self.cpu, {})
        self.assertEqual(self.lookup()["goal"], 500)

    def test_pair_dedup_partial_and_cap_with_stale_generation(self):
        library.upsert(self.cpu, [drama()], NOW)
        old = self.lookup()
        batch = {"fb": [pairs(1)[0], {"title": "TITLE ０!", "body": "story 0."},
                        {"title": "Title 0", "body": "Story 1"}]}
        self.assertEqual(library.accept(self.cpu, old, batch, NOW), 2)
        self.assertEqual(library.accept(self.cpu, old, {"fb": pairs(101), "tt": pairs(101)}, NOW), 198)
        self.assertIsNone(library.next_job(self.cpu, NOW))
        library.update_spend(self.cpu, {"2026-12-23": {"D": 1000}})
        self.assertEqual(library.next_job(self.cpu, NOW)["goal"], 110)
        self.assertEqual(library.accept(self.cpu, old, {"fb": pairs(120), "tt": pairs(120)}, NOW), 20)
        library.update_spend(self.cpu, {"2026-12-23": {"D": 50000}})
        self.assertEqual(library.accept(self.cpu, old, {"fb": pairs(501), "tt": pairs(501)}, NOW), 780)
        row = self.lookup()
        self.assertEqual((row["nf"], row["nt"]), (500, 500))
        self.assertEqual(json.loads(row["fb"])[0], pairs(1)[0])
        self.assertIsNone(library.next_job(self.cpu, NOW))

    def test_failed_job_waits_without_blocking_others(self):
        library.upsert(self.cpu, [drama(priority=2), drama("B"), drama("C", description="")], NOW)
        row = library.next_job(self.cpu, NOW)
        self.assertEqual(row["drama_id"], "D")
        library.accept(self.cpu, row, {}, NOW, "cooldown", 301)
        self.assertEqual(library.next_job(self.cpu, NOW + 300)["drama_id"], "B")
        self.assertEqual(library.next_job(self.cpu, NOW + 301)["drama_id"], "D")
        library.accept(self.cpu, row, {"tt": pairs(1)}, NOW + 301)
        self.assertEqual(self.lookup()["failures"], 0)
        self.assertIsNone(self.lookup()["last_error"])

    def test_round_trip_miss_template_generation_and_incremental_replay(self):
        raw = library.encode({"product_id": 1479, "platform": "fb",
                              "items": [{"content_id": "D"}]}).encode()
        def choose():
            return api.select(raw, self.path)[1]["results"][0]
        self.assertEqual(choose()["source"], "default")
        self.assertEqual(self.pull(), 0)
        self.assertEqual(tuple(self.cpu.execute("SELECT drama_id,language FROM wants").fetchone()), ("D", ""))
        self.assertEqual(self.hk.execute("SELECT count(*) FROM misses").fetchone()[0], 0)
        library.upsert(self.cpu, [drama(), drama()], NOW)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(choose()["source"], "template")
        self.assertEqual(self.pull(), 0)
        self.assertEqual(self.lookup()["priority"], 9)
        library.accept(self.cpu, self.lookup(), {"fb": pairs(1)}, NOW)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(choose()["source"], "ai")
        self.assertEqual(choose()["body"], "Story 0")
        self.assertEqual(self.pull(), 0)
        library.upsert(self.cpu, [drama(name="The Crown Returns")], NOW + 10)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.lookup()["added"], NOW)
        self.assertEqual(self.hk.execute("SELECT name FROM local_pool").fetchone()[0], "The Crown Returns")
        self.assertEqual(choose()["source"], "ai")

    def test_pagination_retains_overflow_and_processes_miss_batches(self):
        library.upsert(self.cpu, [drama(f"D{i}") for i in range(1501)], NOW)
        with self.hk:
            self.hk.executemany("INSERT INTO misses VALUES(?,?,?)",
                                [(f"M{i}", "fr", NOW) for i in range(202)])
        self.assertEqual(self.pull(), 1501)
        self.assertEqual(self.pull(), 0)
        self.assertEqual(self.hk.execute("SELECT count(*) FROM local_pool").fetchone()[0], 1501)
        self.assertEqual(self.cpu.execute("SELECT count(*) FROM wants").fetchone()[0], 202)
        self.assertEqual(self.hk.execute("SELECT count(*) FROM misses").fetchone()[0], 0)

    def test_partial_page_rolls_back_and_retries_reuse_misses(self):
        with self.hk:
            self.hk.execute("INSERT INTO misses VALUES(?,?,?)", ("D", "en", NOW))
        library.upsert(self.cpu, [drama("A")], NOW)
        def break_after_cpu_commit(req):
            rows = sync.exchange(self.cpu, req)
            return rows + rows  # Simulate an invalid out-of-order response.
        with self.assertRaises(ValueError):
            sync.pull(self.hk, break_after_cpu_commit)
        self.assertEqual(self.hk.execute("SELECT count(*) FROM local_pool").fetchone()[0], 0)
        self.assertEqual(self.hk.execute("SELECT count(*) FROM misses").fetchone()[0], 1)
        self.assertEqual(self.pull(), 1)
        self.assertEqual(self.cpu.execute("SELECT count(*) FROM wants").fetchone()[0], 1)
        self.assertEqual(self.hk.execute("SELECT count(*) FROM misses").fetchone()[0], 0)

    def test_reject_invalid_sync_boundary(self):
        for after, needs in [(True, []), (-1, []), (2 ** 63, []), (0, None), (0, [["D", "en"]] * 101)]:
            with self.assertRaises(ValueError):
                sync.exchange(self.cpu, {"after": after, "needs": needs})
        self.assertEqual(self.cpu.execute("SELECT count(*) FROM wants").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
