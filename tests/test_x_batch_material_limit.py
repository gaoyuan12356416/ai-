"""Regression coverage for the original-material account cap in X template batches."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.x_auto_posts.core import XAutoPostStore, XAutoPostStoreError
from features.x_auto_posts.selector import TwoStageSelector
from features.x_auto_posts.service import XAutoPostService
from features.x_auto_posts.validation import normalize_template_payload, ValidationError
from scripts.test_x_auto_post_selector import FakeMetricStore, FakeSource, NOW, drama, material, selector
from scripts.test_x_auto_post_validation import valid_payload


class BatchLimitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "auto.sqlite3"
        self.store = XAutoPostStore(self.path, now_fn=lambda: NOW)
        self.accounts = ["101", "102", "103", "104", "105"]
        bridge = SimpleNamespace(accounts=lambda: [
            dict(id=a, username=a, drama_language="en", publish_eligible=True) for a in self.accounts
        ])
        source = FakeSource([drama("C1", deploy_time=int(NOW.timestamp())-3600)],
                            {"C1": [material("101","C1"), material("102","C1")]})
        self.service = XAutoPostService(self.store, bridge, selector(source, FakeMetricStore()), None, now_fn=lambda: NOW)

    def template(self, limit=None):
        payload = valid_payload(account_ids=self.accounts)
        if limit is not None:
            payload["batch_material_account_limit"] = limit
        return self.service.create_template(payload)["template"]

    def run_args(self, template, key):
        return dict(run_key=key, template_id=template["id"], template_version=template["version"], trigger_type="manual",
                    scheduled_at_utc=NOW, shanghai_date="2026-08-05", publish_time="18:00")

    def task(self, run, account):
        return self.store.create_task(run_id=run.id, account_id=account, language="en",
                                      account_snapshot={"language_source": "account", "drama_language": "en"})

    def reserve(self, task, material_id="101"):
        return self.store.reserve_material(task_id=task.id, material_id=material_id, content_id="C1", series_code="S",
                                           selection_snapshot={"material_window": {"policy":"x-material-window-v1", "days":30}})

    def test_save_copy_legacy_edit_and_validation(self):
        default = self.template()
        self.assertEqual(default["config"]["batch_material_account_limit"], 1)
        args = valid_payload(account_ids=self.accounts, batch_material_account_limit=3)
        changed = self.service.update_template(default["id"], dict(args, expected_version=1))["template"]
        copy = self.service.copy_template(default["id"], {"expected_version": changed["version"]})["template"]
        self.assertEqual(copy["config"]["batch_material_account_limit"], 3)
        args.pop("batch_material_account_limit")
        kept = self.service.update_template(default["id"], dict(args, expected_version=changed["version"]))["template"]
        self.assertEqual(self.store.get_template(kept["id"]).config["batch_material_account_limit"], 3)
        for invalid in (True, None, "", 0, -2, 1.5, 2**53):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                normalize_template_payload(dict(args, batch_material_account_limit=invalid))

    @patch("features.x_auto_posts.service.TwoStageSelector", TwoStageSelector)
    @patch("features.x_material_effects.reuse.client", return_value={"ok":True,"blocked":[]})
    def test_preview_falls_through_and_exhausts_without_persistent_allocations(self, _broker):
        for limit, expected in [(1, ["101","102"]), (2, ["101","101","102","102"])]:
            t = self.template(limit)
            for _ in range(2):
                result = self.service.preview(t["id"], {"expected_version": t["version"]})
                rows = result["preview"]
                self.assertFalse(result["reserved"])
                self.assertEqual([r["selection"]["material"]["material_id"] for r in rows if r["ok"]], expected)
                for row in rows[len(expected):]:
                    self.assertEqual(row["error_code"], "x_auto_no_eligible_material")
                    self.assertIn("本批分配账号上限", row["error_message"])
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("x_auto_batch_material_account","x_auto_run","x_auto_task","x_auto_material_ledger"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)

    @patch("features.x_material_effects.reuse.client", return_value={"ok": True})
    def test_frozen_limit_atomic_under_race_and_retry(self, _broker):
        template = self.template(2)
        run = self.store.create_run(**self.run_args(template,"one"))
        self.assertEqual(run.blacklist_snapshot["batch_material_account_limit"], 2)
        tasks = [self.task(run, a) for a in self.accounts]
        def attempt(task):
            try:
                self.reserve(task)
            except XAutoPostStoreError as exc:
                return exc.code
            return "ok"
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            outcomes = list(pool.map(attempt, tasks))
        self.assertEqual(Counter(outcomes), {"ok": 2, "x_auto_batch_material_limit": 3})
        winner = tasks[outcomes.index("ok")]
        self.assertEqual(self.reserve(winner).task_id, winner.id)
        loser = tasks[outcomes.index("x_auto_batch_material_limit")]
        self.store = XAutoPostStore(self.path, now_fn=lambda: NOW)
        self.assertEqual(self.store.batch_full_material_ids(run.id, loser.account_id, 2), {"101"})
        self.store.release_provisional_material(winner.id, reason="no external queue")
        self.assertEqual(attempt(loser), "x_auto_batch_material_limit")
        self.assertEqual(attempt(winner), "ok")
        self.assertEqual(self.reserve(loser,"102").material_id, "102")
        second = self.store.create_run(**self.run_args(template,"two"))
        self.assertEqual(attempt(self.task(second,loser.account_id)), "ok")

    @patch("features.x_material_effects.reuse.client", return_value={"ok": True})
    def test_completed_sibling_and_legacy_run_reentry(self, _broker):
        t = self.template()
        args = self.run_args(t,"frozen")
        run = self.store.create_run(**args)
        a,b = (self.task(run, aid) for aid in self.accounts[:2])
        self.reserve(a)
        self.store.confirm_material_reservation(a.id, 701)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE x_auto_task SET status='published' WHERE id=?", (a.id,))
        with self.assertRaises(XAutoPostStoreError) as exc:
            self.reserve(b)
        self.assertEqual(exc.exception.code, "x_auto_batch_material_limit")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE x_auto_run SET blacklist_snapshot_json='{}' WHERE id=?", (run.id,))
        old = self.store.create_run(**args)
        self.assertNotIn("batch_material_account_limit", old.blacklist_snapshot)
        self.assertEqual(self.reserve(b).material_id,"101")
