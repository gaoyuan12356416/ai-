"""Cross-process catalog handoff and timeout receipt delivery. No network writes."""
import asyncio
import gc
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from features.fb_page_assignment_v2 import generations, service
from features.fb_page_assignment_v2.alerts import AlertHub, text_for
from features.fb_page_assignment_v2.alerts_server import deliver
from features.fb_page_assignment_v2.ledger import Store
from tests.test_page_v2_catalog import data, make_snapshot


def worker_snapshot():
    head, state = generations._selector.preload()
    return (os.getpid(), head["sha256"], len(state.profiles), gc.get_freeze_count(), gc.isenabled())


class Handoff(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, FB_PAGE_V2_CATALOG=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.first = make_snapshot(self.root, data())
        self.app = service.Assignment(Store(tmp.name), parallel=2)
        await self.app.start()
        self.addAsyncCleanup(self.app.close)
        # Drive the same refresh explicitly for deterministic race tests.
        self.app.stop_refresh.set()
        await self.app.refresh

    async def read(self):
        return await asyncio.get_running_loop().run_in_executor(self.app.pools, worker_snapshot)

    async def test_loading_is_off_request_path_and_inflight_gets_its_own_generation(self):
        old = self.app.pools
        before = await self.read()
        self.assertEqual(before[1:3], (self.first["sha256"], 2))
        self.assertGreater(before[3], 0)
        self.assertTrue(before[4])
        self.assertTrue(self.app.ready())
        second = make_snapshot(self.root, dict(data(), version="20261202T000000000000Z"))
        started, release = threading.Event(), threading.Event()
        def slow(head, parallel):
            started.set()
            release.wait(10)
            return generations.build_pool(head, parallel)
        with patch.object(service, "build_pool", slow):
            change = asyncio.create_task(self.app._refresh_catalog())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                self.assertEqual((await asyncio.wait_for(self.read(), 2))[1], before[1])
            finally:
                release.set()
            await change
        self.assertIsNot(self.app.pools, old)
        self.assertEqual((await self.read())[1], second["sha256"])
        with self.assertRaises(RuntimeError):
            old.submit(os.getpid)

    async def test_invalid_or_superseded_candidate_never_replaces_serving_pool(self):
        old = self.app.pools
        (self.root / "current.json").write_text("{broken")
        with self.assertRaises(ValueError):
            await self.app._refresh_catalog()
        second = make_snapshot(self.root, dict(data(), version="20261202T000000000000Z"))
        candidate = Mock()
        with patch.object(service, "published", side_effect=[second, self.first]), \
                patch.object(service, "build_pool", return_value=candidate):
            await self.app._refresh_catalog()
        candidate.shutdown.assert_called_once_with(wait=True)
        with patch.object(service, "build_pool", side_effect=RuntimeError("invalid archive")):
            with self.assertRaises(RuntimeError):
                await self.app._refresh_catalog()
        self.assertIs(self.app.pools, old)
        self.assertEqual((await self.read())[1], self.first["sha256"])

    async def test_old_pool_drains_without_blocking_new_submissions(self):
        old = self.app.pools
        make_snapshot(self.root, dict(data(), version="20261203T000000000000Z"))
        drain, release = threading.Event(), threading.Event()
        shutdown = old.shutdown
        def blocked(**kwargs):
            drain.set()
            release.wait(10)
            shutdown(**kwargs)
        with patch.object(old, "shutdown", blocked):
            change = asyncio.create_task(self.app._refresh_catalog())
            try:
                self.assertTrue(await asyncio.to_thread(drain.wait, 8))
                self.assertNotEqual((await self.read())[1], self.first["sha256"])
            finally:
                release.set()
            await change


class Memory(unittest.TestCase):
    def test_memory_budget_and_failure_are_local(self):
        with patch.object(generations.sys, "platform", "linux"), \
                patch.object(generations, "_memory_kib", return_value=321*1024) as mem, \
                patch("ctypes.CDLL") as libc:
            self.assertEqual(generations.lock_snapshot(), 0)
            libc.assert_not_called()
            mem.return_value = 2048
            libc.return_value.mlockall.return_value = -1
            self.assertEqual(generations.lock_snapshot(), 0)
            libc.return_value.mlockall.return_value = 0
            self.assertEqual(generations.lock_snapshot(), 2048)
            libc.return_value.mlockall.assert_called_with(5)


class CombinedReceipt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 10000
        self.hub = AlertHub(tmp.name, clock=lambda: self.now)
        self.sender = Mock()
        self.sender.send.return_value = "receipt"
        self.fault = dict(id="timeout-"+"a"*32, kind="timeout", action="fault",
                          external_task_id="123", page_group_id=24, detail="response_deadline", at=self.now)
        self.ok = dict(self.fault, id="ok", action="recovered", external_task_id="777",
                       receipt_task_id="v2_" + "b"*32)
        self.incomplete = dict(available=True, rows=[dict(parent=123, pool=24, queues=2, confirmed_queues=1, ads=3)])
        self.complete = dict(available=True, rows=[dict(parent=123, pool=24, queues=2, confirmed_queues=2, ads=5)])

    def begin(self):
        self.hub.accept({"events": [self.fault, self.ok, self.ok]})
        self.assertTrue(deliver(self.hub, self.sender))
        self.assertFalse(deliver(self.hub, self.sender))
        self.now += 600

    def test_late_completion_is_silent_and_not_a_new_publication(self):
        self.begin()
        with patch("features.fb_page_assignment_v2.publication_receipts.snapshot",
                   side_effect=[self.incomplete, self.incomplete, self.complete]) as lookup:
            for minute in (10, 30, 65):
                self.now = 10000 + minute*60
                self.assertTrue(deliver(self.hub, self.sender))
                self.assertFalse(deliver(self.hub, self.sender))
        self.assertEqual(lookup.call_count, 3)
        self.assertEqual(self.sender.send.call_count, 2)
        self.assertIn("自动复查", text_for(self.sender.send.call_args.args[0]["payload"]))
        self.assertEqual(self.hub.status(), {"sent": 2, "checked": 2})

    def test_persistent_gap_has_one_final_warning_and_handles_lookup_restart(self):
        self.begin()
        self.assertIsNotNone(self.hub.claim())
        self.hub.interrupted()
        with patch("features.fb_page_assignment_v2.publication_receipts.snapshot",
                   return_value={"available": False}):
            for minute in (10, 30, 65):
                self.now = 10000 + minute*60
                self.assertTrue(deliver(self.hub, self.sender))
            self.now += 4000
            self.assertFalse(deliver(self.hub, self.sender))
        self.assertEqual(self.sender.send.call_count, 3)
        text = text_for(self.sender.send.call_args.args[0]["payload"])
        self.assertIn("仍待核实", text)
        self.assertNotIn("发布失败", text)

    def test_wrong_pool_not_complete_and_unknown_delivery_not_retried(self):
        self.begin()
        self.complete["rows"][0]["pool"] = 57
        with patch("features.fb_page_assignment_v2.publication_receipts.snapshot", return_value=self.complete):
            self.sender.send.side_effect = TimeoutError()
            self.assertTrue(deliver(self.hub, self.sender))
        text = text_for(self.sender.send.call_args.args[0]["payload"])
        self.assertIn("尚未查到", text)
        self.assertNotIn("5 个不同广告 ID", text)
        self.hub.interrupted()
        self.assertEqual(self.hub.status(), {"unknown": 1, "sent": 1, "pending": 1})
        self.assertFalse(deliver(self.hub, self.sender))

    def test_legacy_followup_is_sent_once_with_no_new_rechecks(self):
        self.begin()
        with self.hub.db(True) as db:
            import json
            row = db.execute("SELECT id,payload FROM message WHERE mode='publication'").fetchone()
            legacy = json.loads(row["payload"])
            for k in ("check_start", "recovered_at", "late"):
                legacy.pop(k)
            db.execute("UPDATE message SET payload=? WHERE id=?", (json.dumps(legacy), row["id"]))
        with patch("features.fb_page_assignment_v2.publication_receipts.snapshot", return_value=self.incomplete):
            self.assertTrue(deliver(self.hub, self.sender))
        self.now += 4000
        self.assertFalse(deliver(self.hub, self.sender))
        self.assertNotIn("后续调用已恢复", text_for(self.sender.send.call_args.args[0]["payload"]))

    def test_nonnumeric_timeout_still_reports_recovery_immediately(self):
        self.hub.accept({"events": [dict(self.fault, external_task_id="abc"), self.ok]})
        for mode in ("first", "recovered"):
            msg = self.hub.claim()
            self.assertEqual(msg["payload"]["mode"], mode)
            self.hub.finish(msg, "sent")
        self.assertIsNone(self.hub.claim())
