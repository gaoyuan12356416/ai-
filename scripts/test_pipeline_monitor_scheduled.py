"""Incremental membership, timer, failure and collector isolation tests."""
import datetime as dt
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from features.pipeline_dispatch import monitor_refresh as timer, snapshots, views
from features.pipeline_dispatch.core import DispatchError, DispatchStore, stamp
from features.pipeline_dispatch.service import Coordinator


class ScheduledMonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = dt.datetime(2026, 12, 22, 15, 59, 57, tzinfo=dt.timezone.utc)
        self.s = DispatchStore(Path(tmp.name) / "test.db", lambda: self.now)
        self.actor = dict(is_admin=False, user_id="a", tenant_key="one", allowed_modules=["x_accounts"],
                          allowed_channels=["x"])
        self.s.source_health("x", "manual")

    def job(self, key, **kw):
        return dict(dict(source_key=key, source_id=key, channel="x", stage="publish", family="manual",
                         owner_user_id="a", owner_tenant_key="one", required_module="x_accounts"), **kw)

    def tasks(self, **filters):
        return views._query_snapshot(self.s, "tasks", self.actor, filters)

    def test_receipt_ownership_status_and_midnight(self):
        job = self.s.offer(self.job("one"))
        with self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='failed',finished_at=?,node_id='host' WHERE id=?",
                      (stamp(self.now), job["id"]))
        self.assertEqual(self.tasks(host_id="host", status="failed")["total"], 1)
        self.now += dt.timedelta(seconds=5)
        self.assertEqual(self.tasks()["total"], 1)
        self.s.record_publication(job["id"], {"source_key": "one", "publish_id": "ok"}, True)
        self.assertEqual(self.tasks()["total"], 0)
        self.assertEqual(self.tasks(window="hour")["total"], 1)
        with self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='unknown'")
        self.assertEqual(self.tasks()["total"], 1)
        with self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='failed'")
            c.execute("DELETE FROM pipeline_publication")
        self.assertEqual(self.tasks()["total"], 1)
        with self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET source_status='skipped'")
        self.assertEqual(self.tasks()["total"], 0)
        with self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET source_status='',owner_tenant_key='two'")
        self.assertEqual(self.tasks()["total"], 0)
        with self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET owner_tenant_key='one',hold_reason='metadata_only'")
        self.assertEqual(self.tasks()["total"], 1)
        self.assertEqual(views._query_snapshot(self.s, "summary", self.actor, {"window": "hour"})["totals"]["abnormal"], 0)

    def test_open_bucket_repair_and_rollback(self):
        for i in range(6):
            self.s.offer(self.job(str(i)))
        with self.assertRaises(RuntimeError), self.s.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='completed'")
            raise RuntimeError()
        self.assertEqual(self.tasks()["total"], 6)
        with self.s.transaction() as c:
            c.execute("DROP TRIGGER pipeline_monitor_open_update")
            c.execute("UPDATE pipeline_job SET status='completed' WHERE id<=2")
            snapshots.install(c)
            snapshots.install(c)
            self.assertEqual(c.execute("SELECT SUM(n) FROM pipeline_monitor_open_counts").fetchone()[0], 4)
        page = self.tasks(limit=2)
        other = self.tasks(limit=2, cursor=page["next_cursor"])
        self.assertEqual([v["id"] for v in page["items"] + other["items"]], [6, 5, 4, 3])
        self.assertEqual(other["total"], 4)

    def test_timer_warms_without_clients_and_isolates_grants(self):
        self.s.offer(self.job("one"))
        done = {name: threading.Event() for name in timer.NAMES}
        stop = threading.Event()
        def compute(store, name, actor, filters):
            data = views._query_snapshot(store, name, actor, filters)
            done[name].set()
            return data
        pool = self.s.monitor_snapshots = timer.ScheduledSnapshots(self.s, compute)
        pool.start(stop)
        try:
            for ready in done.values():
                self.assertTrue(ready.wait(4))
            response = views.query(self.s, "tasks", self.actor, {})
            self.assertEqual(response["total"], 1)
            response["items"].clear()
            self.assertEqual(views.query(self.s, "tasks", dict(self.actor, allowed_modules=[]), {})["total"], 0)
            self.assertEqual(len(views.query(self.s, "tasks", self.actor, {})["items"]), 1)
            self.assertEqual(views.query(self.s, "tasks", dict(self.actor, tenant_key="two"), {})["total"], 0)
            with self.assertRaises(DispatchError):
                views.query(self.s, "tasks", self.actor, {"channel": "fb"})
        finally:
            stop.set()
            pool.join()

    def test_timeout_never_relabels_old_data_or_leaks_exception(self):
        pool = self.s.monitor_snapshots = timer.ScheduledSnapshots(self.s, views._query_snapshot)
        first = pool.read("tasks", self.actor, {})
        pool.read("summary", self.actor, {})
        entry = pool._entry("tasks", self.actor, {})
        with patch.object(pool, "compute", side_effect=sqlite3.OperationalError("interrupted")):
            pool._refresh(entry)
            saved = pool.read("tasks", self.actor, {})
            self.assertTrue(saved["meta"]["refresh_failed"])
            self.assertEqual(first["generated_at"], saved["generated_at"])
            self.assertTrue(any("明细快照刷新超时" in w for w in pool.read("summary", self.actor, {})["warnings"]))
            self.now += dt.timedelta(seconds=5)  # crosses Beijing midnight within TTL
            with self.assertRaises(DispatchError):
                pool.read("tasks", self.actor, {})
        self.now += dt.timedelta(seconds=60)
        self.assertTrue(pool.read("summary", self.actor, {})["collection_delayed"])
        self.assertFalse(pool.read("tasks", self.actor, {})["meta"]["refresh_failed"])

    def test_deadline_and_warning_recovery(self):
        pool = self.s.monitor_snapshots = timer.ScheduledSnapshots(self.s, views._query_snapshot)
        with patch.object(timer, "QUERY_SECONDS", -1):
            with self.assertRaises(DispatchError):
                pool.read("summary", self.actor, {})
        with patch.object(timer, "WARN_SECONDS", 0):
            value = pool.read("summary", self.actor, {})
            self.assertTrue(any("接近查询时限" in w for w in value["warnings"]))
        pool.invalidate()
        self.assertFalse(any("接近查询时限" in w for w in pool.read("summary", self.actor, {})["warnings"]))

    def test_bad_receipt_rolls_back_only_its_offer(self):
        job = self.s.offer(self.job("bad"))
        self.s.record_publication(job["id"], {"source_key": "bad", "publish_id": "immutable"}, True)
        rows = [self.job("first"), self.job("bad", status="published", publish_id="conflict"), self.job("last")]
        reg = SimpleNamespace(offer_sources={id(r): "x:manual" for r in rows})
        owner = Coordinator(self.s, reg, internal_token="i" * 32, master_key="m" * 32)
        self.assertEqual(owner._project(rows), {"x:manual": "projection_failed"})
        self.assertEqual(self.tasks()["total"], 3)
        with self.s.transaction() as c:
            self.assertEqual(c.execute("SELECT publish_id FROM pipeline_publication").fetchone()[0], "immutable")
            self.assertEqual(c.execute("SELECT status FROM pipeline_job WHERE source_key='bad'").fetchone()[0], "queued")
