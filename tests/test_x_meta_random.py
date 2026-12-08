"""Offline acceptance for per-channel times, midnight preparation and no early writes."""
import contextlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from features import social_random_schedule as daily
from features.x_auto_posts import target_schedule as target
from features.x_auto_posts.core import XAutoPostStoreError
from features.x_auto_posts.publisher import AutoLiveGates
from features.x_auto_posts.validation import normalize_template_payload, ValidationError
from scripts.test_x_auto_post_service import XAutoPostServiceTests
from scripts.test_x_auto_post_validation import valid_payload


class DrawTests(unittest.TestCase):
    def test_matches_meta_sampler_for_same_target_and_window(self):
        from features.fb_auto_posts.target_schedule import page_times
        for count, start, end in [(1, "08:00", "23:00"), (3, "01:15", "23:55"), (24, "00:00", "23:59")]:
            config = {"schedule": dict(mode="random", daily_count=count, start=start, end=end)}
            for account in ("101", "102", "103"):
                for day in ("2026-12-09", "2026-12-10"):
                    times = target.account_times(config, account, day, 2, 9)
                    self.assertEqual(times, page_times(config, account, day, 2, 9))
                    self.assertEqual(len(times), count)
                    self.assertTrue(all(start <= t <= end and not t.endswith(":00") for t in times))
                    minutes = [int(t[:2])*60+int(t[3:]) for t in times]
                    self.assertTrue(all(b-a >= 60 for a,b in zip(minutes, minutes[1:])))

    def test_window_validation_and_legacy_full_day(self):
        result = normalize_template_payload(valid_payload(schedule={"mode":"random","daily_count":24}))
        self.assertNotIn("start", result["schedule"])
        for schedule in [dict(mode="random",daily_count=2,start="10:00",end="11:00"),
                         dict(mode="random",daily_count=1,start="24:00",end="25:00")]:
            with self.assertRaises(ValidationError):
                normalize_template_payload(valid_payload(schedule=schedule))


class TargetDayTests(unittest.TestCase):
    def setUp(self):
        self.fixture = XAutoPostServiceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store, self.clock = self.fixture.store, self.fixture.clock
        self.profile = patch("features.x_growth_profile.store.publish_profile_context", return_value={})
        self.profile.start(); self.addCleanup(self.profile.stop)
        self.service = self.fixture.service(AutoLiveGates(True, True, True))
        with self.store._transaction() as conn:
            conn.execute("UPDATE social_random_policy SET effective_date='2026-08-12'")

    def template(self, count=2, enabled=True):
        payload = valid_payload(schedule=dict(mode="random", daily_count=count, start="01:15", end="23:55"), batch_material_account_limit=1)
        created = self.service.create_template(self.fixture.actor(payload))["template"]
        if enabled:
            self.service.set_enabled(created["id"], True, self.fixture.actor({"expected_version":1}))
        return created

    def midnight(self):
        self.clock.value = datetime(2026,8,11,16,0,tzinfo=timezone.utc)

    def test_midnight_creates_batches_with_independent_task_times_and_no_replay(self):
        self.template(); self.midnight()
        result = self.service.tick()
        self.assertEqual(len(result["created_runs"]), 2)
        tasks = self.store.list_tasks()
        self.assertEqual(len(tasks), 4)
        self.assertEqual({t.schedule_policy for t in tasks}, {daily.POLICY})
        by_account = {a: sorted(t.scheduled_at_utc for t in tasks if t.account_id == a) for a in ("101","102")}
        self.assertNotEqual(by_account["101"], by_account["102"])
        for rid in result["created_runs"]:
            self.assertEqual(len(self.store.list_tasks(run_id=rid)), 2)
            self.assertEqual(self.store.get_run(rid).blacklist_snapshot["batch_material_account_limit"], 1)
        original = [(t.id,t.scheduled_at_utc) for t in tasks]
        self.assertEqual(self.service.tick()["created_runs"], [])
        self.assertEqual([(t.id,t.scheduled_at_utc) for t in self.store.list_tasks()], original)
        claim = self.store.claim_next_executable_task(worker_id="fixture", lease_seconds=60, now=self.clock.value)
        self.assertEqual(claim.claim_phase, "selection")
        with self.store._transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM social_random_slot WHERE native_id<>''").fetchone()[0], 4)
            conn.execute("UPDATE x_auto_task SET status='ready',claim_token='',lease_expires_at_utc='' ")
        self.assertIsNone(self.store.claim_next_executable_task(worker_id="fixture", lease_seconds=60, now=self.clock.value))

    def test_edit_reenable_keeps_frozen_day_and_next_day_uses_new_config(self):
        template = self.template(); self.midnight(); self.service.tick()
        old = [(t.id,t.scheduled_at_utc) for t in self.store.list_tasks()]
        updated = self.service.update_template(template["id"], self.fixture.actor(dict(valid_payload(
            schedule=dict(mode="random",daily_count=1,start="09:15",end="21:55")), expected_version=1)))["template"]
        self.service.set_enabled(template["id"], True, self.fixture.actor({"expected_version":updated["version"]}))
        self.assertEqual(self.service.tick()["created_runs"], [])
        self.assertEqual([(t.id,t.scheduled_at_utc) for t in self.store.list_tasks()], old)
        self.clock.value += timedelta(days=1)
        result = self.service.tick()
        self.assertEqual(len(result["created_runs"]),1)
        self.assertEqual(self.store.get_run(result["created_runs"][0]).template_version, 2)

    def test_new_enable_waits_next_day_and_no_legacy_future_preview(self):
        self.template()
        self.clock.value = datetime(2026,8,11,15,50,tzinfo=timezone.utc)
        self.service.tick()
        self.assertTrue(all(r.shanghai_date != "2026-08-12" for r in self.store.list_runs()))
        self.midnight()
        other = self.template()
        self.service.tick()
        self.assertFalse(self.store.list_runs(template_id=other["id"]))

    def test_bad_account_does_not_prevent_other_account(self):
        self.template(); self.midnight()
        self.fixture.bridge.accounts_by_id["102"]["publish_eligible"] = False
        self.service.tick()
        tasks = self.store.list_tasks()
        self.assertEqual({t.status for t in tasks if t.account_id=="101"}, {"pending"})
        self.assertEqual({t.status for t in tasks if t.account_id=="102"}, {"skipped"})

    @patch("features.x_material_effects.reuse.client", return_value={"ok":True})
    def test_material_limit_is_shared_by_differently_timed_accounts(self, _broker):
        self.template(); self.midnight()
        rid = self.service.tick()["created_runs"][0]
        a,b = self.store.list_tasks(run_id=rid)
        args = dict(material_id="101", content_id="C1", series_code="S",
                    selection_snapshot={"material_window":{"policy":"x-material-window-v1","days":30}})
        self.store.reserve_material(task_id=a.id, **args)
        with self.assertRaises(XAutoPostStoreError) as caught:
            self.store.reserve_material(task_id=b.id, **args)
        self.assertEqual(caught.exception.code,"x_auto_batch_material_limit")


class NativeBoundaryTests(unittest.TestCase):
    def test_execution_bridge_must_preserve_frozen_time(self):
        from dataclasses import replace
        from scripts.test_x_auto_post_publisher import XAutoPostPublisherTests, FakeBridge
        from features.x_auto_posts.publisher import AutoPostExecutionError
        fixture = XAutoPostPublisherTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        task = replace(fixture.task, material_id="701", schedule_policy=daily.POLICY,
                       scheduled_at_utc="2099-12-09T12:27:00+00:00")
        bridge = FakeBridge(task)
        executor = fixture._executor(bridge)
        run = bridge._run()
        with self.assertRaises(AutoPostExecutionError):
            executor._validate_run_identity(task, run)
        run.update(schedule_policy=daily.POLICY, planned_publish_at_utc=task.scheduled_at_utc)
        self.assertEqual(executor._validate_run_identity(task, run)["id"], run["id"])

    def test_native_prepares_future_video_without_opening_publish(self):
        from scripts.test_pipeline_x_native import NativeTests
        from features.x_posts import service as posts
        fixture = NativeTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        queue = fixture.queue(auto=True)
        with fixture.bridge.connect() as conn:
            conn.execute("UPDATE x_post_manual_run SET schedule_policy=?,planned_publish_at_utc=? WHERE id=?",
                         (daily.POLICY, "2099-12-09T12:27:00+00:00", queue["manual_run_id"]))
        job, descriptor, artifact = fixture.preflight(queue)
        fixture.bridge.complete(job, {"artifact":artifact}, job)
        publish_job = fixture.job(queue, "publish")
        with self.assertRaises(posts.XPostError) as caught:
            fixture.bridge.reserve(publish_job,publish_job)
        self.assertEqual(caught.exception.code,"x_post_schedule_not_due")
        with fixture.bridge.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM pipeline_x_claim WHERE stage='publish'").fetchone()[0],0)

    def test_future_plan_is_idempotent_preparable_but_not_publishable(self):
        from features.x_posts import service as posts
        from scripts.test_x_post_priority_manual_store import material_candidate
        with tempfile.TemporaryDirectory() as temp:
            store = posts.XPostStore(Path(temp)/"native.sqlite3")
            args = ("701",2,"future-701","template-17",3,"{{drama_name}}\n{{desc}}\n{{url}}",{"user_id":"fixture","name":"Fixture"})
            kwargs = dict(schedule_policy=daily.POLICY,planned_publish_at_utc="2099-12-09T10:27:00+00:00")
            run = store.create_auto_template_run(*args,**kwargs)
            self.assertEqual(run["schedule_policy"],daily.POLICY)
            self.assertFalse(store.create_auto_template_run(*args,**kwargs)["created"])
            with self.assertRaises(posts.XPostError):
                store.create_auto_template_run(*args,**dict(kwargs,planned_publish_at_utc="2099-12-09T11:27:00+00:00"))
            queue = store.create_manual_plan(run["id"],[material_candidate(run,2,"701")],trigger_source="auto_template")["queues"][0]
            with self.assertRaises(posts.XPostError) as caught:
                store.assert_target_random_due(queue["id"])
            self.assertEqual(caught.exception.code,"x_post_schedule_not_due")
            from features.pipeline_dispatch.x_native import XNativeBridge
            from types import SimpleNamespace
            bridge = XNativeBridge(SimpleNamespace(POST_DB_PATH=store.db_path))
            job = dict(channel="x", family="queue", source_id=str(queue["id"]), source_key="x:queue:"+str(queue["id"]), stage="publish", generation=1, claim_token="c"*32)
            with self.assertRaises(posts.XPostError):
                bridge.reserve(job, job)
            with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM pipeline_x_claim WHERE stage='publish'").fetchone()[0],0)

            self.assertTrue(store.assert_target_random_due(queue["id"],now=datetime(2099,12,10,tzinfo=timezone.utc)))
            with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM x_post_publish_log WHERE attempt_count>0").fetchone()[0],0)


def load_tests(loader, tests, pattern):
    suite=unittest.TestSuite()
    for cls in (DrawTests,TargetDayTests,NativeBoundaryTests):
        suite.addTests(loader.loadTestsFromTestCase(cls))
    return suite


if __name__ == "__main__":
    unittest.main()
