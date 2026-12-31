"""Exercise the template list and controls against temporary SQLite ledgers."""
import unittest
from datetime import datetime
from unittest.mock import patch

import test_clip_batches as fixtures
from ai_video_editing.runtime import Fault
from clip_batches import daily, recut_schedule, template_runs
from clip_batches.store import TZ


class TemplateRuns(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.Batches()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.call = self.f.call

    def test_same_name_batch_scope_and_delete_preserves_work(self):
        self.f.draft()
        bid = self.call("/batches", self.f.req)["id"]
        second = self.call("/templates", self.f.cfg)
        first = self.f.tpl
        rows = {r["id"]: r for r in self.call("/templates")["items"]}
        self.assertNotIn("execution", rows[second["id"]])
        run = rows[first["id"]]["execution"]
        batch = self.call("/batches/" + bid)
        self.assertEqual((run["batch"], run["at"], run["status"]), (bid, batch["created_at"], "running"))
        self.assertFalse(run["attention"])
        self.assertEqual(self.call("/templates", actor=self.f.other)["items"], [])
        with self.assertRaises(Fault):
            self.call("/templates/delete", first, self.f.other)
        self.call("/templates/delete", first)
        self.assertEqual([r["id"] for r in self.call("/templates")["items"]], [second["id"]])
        self.assertEqual(self.call("/batches/" + bid), batch)
        self.assertEqual(self.call("/batches", self.f.req)["id"], bid)
        with self.assertRaises(Fault):
            self.call("/templates", dict(first, version=2))
        with self.assertRaises(Fault):
            self.call("/templates/toggle", dict(first, version=2))
        with self.assertRaises(Fault):
            self.call("/preview", dict(template_id=first["id"], version=2, kind="resource",
                                       rows=[dict(id="RES_2", count=1)]))

    def test_version_control_manual_and_scheduled_plans(self):
        for opts in ({}, dict(recut=dict(kind="drama", rows=[dict(id="A", count=1)],
                                         times=["09:00", "15:00"], scheduled=True))):
            tpl = self.call("/templates", dict(self.f.cfg, **opts))
            if opts:
                admin = dict(self.f.other, admin=True)
                for action in ("toggle", "delete"):
                    with self.assertRaises(Fault):
                        self.call("/templates/" + action, dict(tpl, enabled=False), admin)
            off = self.call("/templates/toggle", dict(tpl, enabled=False))
            self.assertFalse(off["enabled"])
            self.assertNotIn("schedule_today", self.call("/templates")["items"][0])
            with self.assertRaises(Fault):
                self.call("/templates/delete", tpl)
            with self.assertRaises(Fault):
                self.call("/templates/toggle", dict(off, enabled="false"))
            on = self.call("/templates/toggle", dict(off, enabled=True))
            self.assertTrue(on["enabled"])
            self.assertEqual(on["version"], 3)
            self.assertEqual(on.get("recut"), tpl.get("recut"))
            current = self.call("/templates")["items"][0]
            self.assertEqual(bool(current.get("schedule_today", {}).get("next_at")), bool(opts))
        with self.assertRaises(Fault):
            self.call("/templates/delete", dict(id="daily-mobo", version=1), dict(self.f.actor, admin=True))

    def test_no_batch_retry_and_overdue_plan(self):
        now = datetime(2026, 12, 29, 9, 5, tzinfo=TZ)
        with patch("clip_batches.store.now", return_value="2026-12-28 08:00:00"):
            t = self.call("/templates", dict(self.f.cfg, recut=dict(kind="rank", scheduled=True, time="09:00")))
        def item():
            with self.f.store.db() as db:
                rows = self.f.store.templates(self.f.actor, db)
                template_runs.annotate(db, self.f.actor, rows, now)
                return rows[0]
        self.assertTrue(item()["schedule_today"]["due"])
        with patch("clip_batches.recut_schedule.time.time", return_value=now.timestamp()):
            recut_schedule.no_batch(self.f.store, t, dict(day="2026-12-29"), "选材待重试", "榜单读取失败")
        current = item()
        self.assertEqual(current["execution"]["at"], "2026-12-29 09:05:00")
        self.assertEqual(current["execution"]["detail"], "榜单读取失败")
        self.assertTrue(current["execution"]["attention"])
        self.assertFalse(current["execution"]["batch"])
        self.assertEqual(current["schedule_today"]["next_at"], "2026-12-29 09:15")
        self.assertTrue(current["schedule_today"]["retry"])

    def test_pending_receipts_and_mixed_channels_never_report_success(self):
        batch = dict(id="b", created_at="2026-12-29 12:00:00", status="ready", stage="全部入库",
                     total=2, stored=2)
        for state, expected in (("核对中","unknown"), ("发布失败","partial"), ("已提交","running"),
                                ("已发布","ready")):
            deliveries = [dict(state="已发布", published=1), dict(state=state)]
            result = template_runs.execution(dict(batch, automation=dict(stage="已发布", deliveries=deliveries)))
            self.assertEqual(result["status"], expected)
        orders = [dict(state="发布失败"), dict(state="发布处理中", published=2)]
        mixed = template_runs.execution(dict(batch, automation=dict(stage="发布处理中", deliveries=orders)))
        self.assertTrue(mixed["attention"])
        self.assertEqual(mixed["detail"], "1 单失败 · 1 单处理中 · 已确认 2 帖")
        self.assertTrue(template_runs.execution(dict(batch, unknown=1))["attention"])
        self.assertEqual(template_runs.execution(dict(batch, status="failed", failed=2))["status"], "failed")

    def test_daily_uses_real_ledger_not_today_placeholder(self):
        now = datetime(2026, 12, 30, 8, 10, tzinfo=TZ)
        yesterday = dict(id="daily-20261229", daily=True, started_at="2026-12-29 08:25:22",
                         stage="全部入库", status="ready", total=1, stored=1)
        with patch.object(daily, "_now", return_value=now), patch.object(daily, "_state", return_value=(True,"active")), \
             patch.object(daily, "_read", side_effect=[dict(status="pending"), yesterday]):
            item = template_runs.independent()
        self.assertEqual(item["execution"]["at"], yesterday["started_at"])
        self.assertEqual(item["schedule_today"]["next_at"], "2026-12-30 08:25")
        self.assertFalse(item["can_edit"])
