import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.clip_batches import daily

DAY = "20261218"
KEY = "daily-" + DAY


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def row(n):
    return dict(sid=str(50000 + n), name=f"剧{n}", lang="pt", synopsis="PRIVATE")


def slot(n, state="verified", day=DAY):
    src = row(n)
    key = (
        f"drama-materials/social/moboreels/{day}/"
        + "a" * 24
        + f"/CODEX_MOBO_{day}_D_{n:02d}_{src['sid']}_pt.mp4"
    )
    return dict(
        number=n,
        row=src,
        cut=dict(body=[[1, 0, 12.2]]),
        state=state,
        material=str(200 + n),
        receipt=str(900 + n),
        poster="PRIVATE",
        req=dict(app_id=3642, content_id=src["sid"], language="pt", url=daily.COS + key),
    )


class DailyTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        for name, value in [
            ("ROOT", self.root),
            ("_now", lambda: dt.datetime(2026, 12, 18, 11, tzinfo=daily.TZ)),
            ("_state", lambda: (True, "active")),
        ]:
            obj = patch.object(daily, name, value)
            obj.start()
            self.addCleanup(obj.stop)
        self.day = self.meta()

    def meta(self, day=DAY, prior=0):
        folder = self.root / "days" / day
        save(
            folder / "meta.json",
            dict(
                tag=f"CODEX_MOBO_{day}_D",
                target=50 - prior,
                prior_today=prior,
                created="2026-12-18T00:25:08+00:00",
            ),
        )
        return folder

    def test_receipts_accepted_but_not_verified(self):
        for i, state in enumerate(["verified", "accepted", "uncertain", "waiting_duration", "reviewed"], 1):
            save(self.day / f"slot-{i:02d}.json", slot(i, state))
        save(self.day / "rejects/34.json", {})
        save(self.day / "unavailable/42.json", {})
        summary = daily.batches()[0]
        self.assertEqual(summary["id"], daily.template()["latest_id"])
        self.assertEqual(summary["created_at"], "2026-12-18 08:25:08")
        self.assertEqual(summary["targets"], [])
        self.assertEqual((summary["stored"], summary["pending_intake"], summary["unknown"]), (1, 3, 1))
        batch = daily.detail(KEY)
        self.assertEqual((batch["finished"], batch["failed"], batch["shortage"]), (5, 0, 0))
        self.assertEqual((batch["rejected"], batch["no_video"]), (1, 1))
        results = [r["outputs"][0] for r in batch["targets"]]
        self.assertEqual([r["material_id"] for r in results], ["201", "", "", "", ""])
        self.assertIn("第1集", results[0]["segments"])
        self.assertTrue(results[0]["url"].startswith(daily.PUBLIC))
        self.assertFalse(results[4]["url"])
        self.assertNotIn("PRIVATE", json.dumps(batch))
        self.assertNotIn(daily.COS, json.dumps(batch))

    def board(self, quotas, **extra):
        meta = json.loads((self.day / "meta.json").read_text())
        meta.update(board_day="2026-12-18", resources=quotas, target=sum(quotas.values()))
        meta.update(extra)
        save(self.day / "meta.json", meta)

    def test_live_board_and_legacy_totals_are_independent(self):
        self.meta("20261217")
        self.board({**{str(i): 2 for i in range(14)}, "last": 3})
        save(self.day / "slot-01.json", slot(1))
        save(self.day / "queue.json", [row(2), row(32)])
        for i in (2, 32):
            save(self.day / f"scratch/{i}/lease.json", dict(number=i, sid=row(i)["sid"]))
        current, old = daily.batches()
        self.assertEqual((current["total"], current["stored"], current["targets"]), (31, 1, []))
        self.assertEqual((old["total"], old["shortage"]), (50, 50))
        self.assertNotIn("50", daily.template()["name"])
        self.assertEqual(current["stage"], "取集与分析 1 项")
        self.assertEqual(len(daily.detail(KEY)["targets"]), 2)
        with patch.object(daily, "_state", return_value=(True, "inactive")):
            past = daily.detail(KEY)
            self.assertEqual((past["status"], past["shortage"]), ("partial", 30))
        self.board({str(i): 2 for i in range(50)})
        save(self.day / "slot-100.json", slot(100))
        batch = daily.detail(KEY)
        self.assertEqual((batch["total"], batch["stored"], len(batch["targets"])), (100, 2, 4))

    def test_board_polling_is_not_production(self):
        self.board({"A": 19})
        self.assertEqual(daily.batches()[0]["status"], "pending")
        for n in range(1, 8):
            save(self.day / f"slot-{n:02d}.json", slot(n))
        for batch in (daily.batches()[0], daily.detail(KEY)):
            self.assertEqual((batch["status"], batch["stored"], batch["finished"],
                              batch["shortage"]), ("partial", 7, 7, 12))
            self.assertIn("暂无在制任务", batch["stage"])
        self.assertEqual(len(daily.detail(KEY)["targets"]), 7)
        save(self.day / "queue.json", [row(8)])
        save(self.day / "scratch/8/lease.json", dict(number=8, sid=row(8)["sid"]))
        self.assertEqual(daily.batches()[0]["status"], "running")
        save(self.day / "slot-08.json", slot(8, "accepted"))
        self.assertEqual(daily.batches()[0]["status"], "pending")

    def test_receipt_replacement_in_same_filesystem_tick(self):
        self.board({"A": 1})
        path = self.day / "slot-01.json"
        save(path, slot(1, "accepted"))
        modified = path.stat().st_mtime_ns
        self.assertEqual(daily.batches()[0]["status"], "pending")
        save(path, slot(1, "verified"))
        os.utime(path, ns=(modified, modified))
        self.assertEqual(daily.detail(KEY)["status"], "ready")

    def test_board_waits_for_ranking_and_receipts(self):
        self.board({})
        waiting = daily.detail(KEY)
        self.assertIsNone(waiting["total"])
        self.assertEqual(waiting["status"], "pending")
        self.board({"A": 2})
        save(self.day / "slot-01.json", slot(1))
        save(self.day / "slot-02.json", slot(2, "accepted"))
        pending = daily.detail(KEY)
        self.assertEqual((pending["status"], pending["finished"], pending["stored"]), ("pending", 2, 1))
        save(self.day / "slot-02.json", slot(2))
        self.assertEqual(daily.batches()[0]["status"], "ready")
        self.board({"A": 2, "B": 3}, board_error="PRIVATE")
        stale = daily.detail(KEY)
        self.assertEqual((stale["total"], stale["stored"], stale["status"]), (5, 2, "running"))
        self.assertNotIn("PRIVATE", json.dumps(stale))
        self.board({"A": 2}, target=3)
        self.assertTrue(daily.detail(KEY)["unavailable"])
        self.board({"A": 2}, board_day="2026-12-17")
        self.assertTrue(daily.detail(KEY)["unavailable"])

    def test_reserved_number_is_not_counted_twice(self):
        save(self.day / "queue.json", [row(i) for i in range(1, 4)])
        for i in range(1, 4):
            save(self.day / f"scratch/{i:04d}-5000{i}/lease.json", dict(number=i, sid=str(50000 + i)))
        save(self.day / "scratch/0002-50002/source.json", {})
        save(self.day / "scratch/0002-50002/v1/plan.json", {})
        save(self.day / "slot-01.json", slot(1))
        batch = daily.detail(KEY)
        self.assertEqual([t["stage"] for t in batch["targets"]], ["已入库", "渲染与检查", "取集与分析"])
        self.assertEqual(batch["finished"], 1)
        for i in range(2, 51):
            save(self.day / f"slot-{i:02d}.json", slot(i))
        completed = daily.detail(KEY)
        self.assertEqual(len(completed["targets"]), 50)
        self.assertEqual((completed["status"], completed["stored"]), ("ready", 50))

    def test_prior_count_is_per_day_and_rollover_preserves_yesterday(self):
        day = "20261217"
        old = self.meta(day, prior=1)
        save(self.root / "prior.json", dict(date=day, items=[dict(id="8", sid="50003", cut={})]))
        save(old / "queue.json", [row(3)])
        save(old / "slot-01.json", slot(1, day=day))
        self.assertEqual([x["finished"] for x in daily.batches()], [0, 2])
        previous = daily.detail("daily-" + day)
        self.assertEqual((previous["status"], previous["shortage"]), ("partial", 48))
        self.assertEqual(previous["targets"][-1]["outputs"][0]["material_id"], "8")
        (self.day / "meta.json").unlink()
        with patch.object(daily, "_now", return_value=dt.datetime(2026, 12, 18, 2, tzinfo=daily.TZ)):
            self.assertEqual([x["status"] for x in daily.batches()], ["pending", "running"])

    def test_untrusted_path_or_url_and_damaged_slot(self):
        for bad in ("daily-20261219", "daily-20260300", "daily-20261218/../", "daily-../../ok", "other"):
            self.assertIsNone(daily.detail(bad))
        forged = slot(1)
        forged["req"]["url"] += "?signed=PRIVATE"
        save(self.day / "slot-01.json", forged)
        save(self.day / "slot-02.json", slot(1))
        unbound = slot(3)
        unbound.pop("receipt")
        save(self.day / "slot-03.json", unbound)
        batch = daily.detail(KEY)
        self.assertFalse(batch["targets"][0]["outputs"][0]["url"])
        self.assertEqual((batch["finished"], batch["stored"], batch["unknown"]), (2, 1, 1))
        self.assertEqual(batch["status"], "partial")
        save(self.day / "meta.json", {})
        self.assertTrue(daily.detail(KEY)["unavailable"])


if __name__ == "__main__":
    unittest.main()
