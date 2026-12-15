"""Offline acceptance tests for daily DW coverage and X midnight income."""
import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import test_x_mobo_upcoming as fixture
from features.x_auto_posts.publisher import AutoPostExecutor, _ClaimedSelectionStore
from features.x_auto_posts.selector import NoEligibleMaterial, SelectionError
from features.x_material_effects import selection as effects
from features.x_tag_publish.release_coverage import WaitForRelease, launch_anchor
from scripts.test_x_auto_post_selector import FakeSource, FakeValidator, drama, material, rules, request


class Prelaunch(unittest.TestCase):
    def selector(self, store):
        from features.x_auto_posts.repositories import complete_beijing_dates
        with patch.object(fixture, 'FakeMetricStore', return_value=fixture.FakeMetricStore(
                ready_dates=complete_beijing_dates(self.now, 7))):
            return fixture.UpcomingTests.selector(self, store)

    task = fixture.UpcomingTests.task
    run_slot = fixture.UpcomingTests.run_slot
    req = fixture.UpcomingTests.req

    def setUp(self):
        fixture.UpcomingTests.setUp(self)
        self.config.update(material_products=['Dramawave'], account_ids=['100','101','102'],
                           schedule={'mode': 'random', 'daily_count': 2})
        template = self.store.create_template(name='DW', config=self.config, confirmation={'accepted': True})
        self.template = self.store.set_template_enabled(template.id, True, expected_version=1)
        self.anchor = int(self.now.timestamp())
        self.source = FakeSource([drama('C1', deploy_time=self.anchor+3600),
                                  drama('C2', deploy_time=self.anchor+86400),
                                  drama('C3', deploy_time=self.anchor+86401)],
                                 {'C1': [material('101','C1'), material('102','C1')],
                                  'C3': [material('301','C3')]})
        self.validator = FakeValidator()

    def test_wait_and_resume_original_task_with_frozen_window(self):
        run = self.run_slot('first', 'auto')
        task1, task2 = self.task(run), self.task(run, '101')
        selector = self.selector(self.store)
        result = selector.select_and_reserve(self.req(run, task1))
        self.assertEqual(result.drama.content_id, 'C1')
        self.assertEqual(self.store.get_task(task1.id).selection['release_coverage']['catalog_ids'], ['C1', 'C2'])
        claim = self.store.claim_next_executable_task(worker_id='fixture', lease_seconds=180, now=self.now,
                                                     candidate_guard=lambda tid: tid == task2.id)
        self.assertEqual(claim.task.id, task2.id)
        token = claim.reveal_claim_token()
        with self.assertRaises(WaitForRelease) as waiting:
            self.selector(_ClaimedSelectionStore(self.store, token)).select_and_reserve(self.req(run, task2))
        AutoPostExecutor._retry_or_fail(SimpleNamespace(store=self.store, _now=lambda: self.now),
                                        claim.task, 'selection', waiting.exception, token)
        self.assertEqual(self.store.get_task(task2.id).status, 'retry_wait')
        self.assertIsNone(self.store.get_task_reservation(task2.id))
        self.assertEqual(waiting.exception.retry_at, self.now+timedelta(minutes=15))
        self.now += timedelta(hours=26)
        self.source.materials['C2'] = [material('201','C2')]
        claim = self.store.claim_next_executable_task(worker_id='fixture', lease_seconds=180, now=self.now,
                                                     candidate_guard=lambda tid: tid == task2.id)
        current = self.selector(_ClaimedSelectionStore(self.store, claim.reveal_claim_token()))
        self.assertEqual(current.select_and_reserve(self.req(run, task2)).drama.content_id, 'C2')
        self.assertEqual(self.source.drama_call['deploy_since_epoch'], self.anchor)
        self.assertEqual(self.source.drama_call['now_epoch'], self.anchor + 86400)
        self.assertTrue(current.select_and_reserve(self.req(run, task2)).idempotent)
        self.assertEqual(self.store.get_task(task2.id).scheduled_at_utc, self.now.isoformat())

    def test_another_run_protects_last_slot_and_respects_pause_and_deadline(self):
        r1, r2 = self.run_slot('first','auto'), self.run_slot('second','auto')
        t1, t2 = self.task(r1), self.task(r2, '101')
        sel = self.selector(self.store)
        sel.select_and_reserve(self.req(r1,t1))
        with self.assertRaises(WaitForRelease):
            sel.select_and_reserve(self.req(r2,t2))
        self.now += timedelta(hours=49)
        sel = self.selector(self.store)
        with self.assertRaises(NoEligibleMaterial):
            sel.select_and_reserve(self.req(r2,t2))
        self.store.set_template_enabled(self.template.id, False, expected_version=1)
        with self.assertRaises(NoEligibleMaterial) as paused:
            sel.select_and_reserve(self.req(r2,t2))
        self.assertIn('x_dw_prelaunch_paused', paused.exception.rejection_counts)

    def test_same_run_race_cannot_bind_two_unseen_copies(self):
        run = self.run_slot('race','auto')
        t1, t2 = self.task(run), self.task(run,'101')
        self.selector(self.store).select_and_reserve(self.req(run,t1))
        with self.assertRaises(fixture.XAutoPostStoreError) as changed:
            self.store.reserve_material(t2.id, material_id='102', content_id='C1', series_code='S-C1',
                                        selection_snapshot=self.store.get_task(t1.id).selection)
        self.assertEqual(changed.exception.code, 'x_dw_coverage_changed')
        self.assertIsNone(self.store.get_task_reservation(t2.id))

    def test_inventory_includes_no_account_languages_and_ignores_blocked(self):
        from features.x_tag_publish.release_coverage import inventory, summary
        source = SimpleNamespace(schema='test', _stream_select=lambda *args: [
            dict(content_id='C1',language='en'),dict(content_id='C2',language='fr'),
            dict(content_id='C3',language='de')])
        plan = inventory(source, self.config, '2026-12-14', {'C3'})
        run = self.run_slot('plan','auto')
        report = summary(plan, [self.task(run)])
        self.assertEqual(report['total'], 2)
        self.assertEqual(report['no_language_account'], ['C2'])

    def test_manual_unchanged_and_midnight_does_not_drift(self):
        run = self.run_slot()
        self.source.materials.clear()
        with self.assertRaises(NoEligibleMaterial):
            self.selector(self.store).select_and_reserve(self.req(run, self.task(run)))
        from dataclasses import replace
        fixed = replace(run, schedule_policy='target_midnight_v1', shanghai_date='2026-12-14')
        self.assertEqual(launch_anchor(fixed), int(datetime.fromisoformat('2026-12-14T00:00:00+08:00').timestamp()))


class AllPrelaunchSlots(unittest.TestCase):
    selector, run_slot, task, req = Prelaunch.selector, Prelaunch.run_slot, Prelaunch.task, Prelaunch.req

    def setUp(self):
        Prelaunch.setUp(self)
        target = patch('features.x_tag_publish.release_coverage.NEW_ACCOUNT_TEMPLATE_ID', self.template.id)
        target.start()
        self.addCleanup(target.stop)
        self.run = self.run_slot('new-accounts', 'auto')
        self.tasks = [self.task(self.run, str(i)) for i in (100, 101, 102)]
        self.source.dramas = self.source.dramas[:1]
        self.source.materials = {}

    def wait(self, task):
        claim = self.store.claim_next_executable_task(worker_id='fixture', lease_seconds=180, now=self.now,
                                                     candidate_guard=lambda tid: tid == task.id)
        self.assertIsNotNone(claim)
        token = claim.reveal_claim_token()
        with self.assertRaises(WaitForRelease) as caught:
            self.selector(_ClaimedSelectionStore(self.store, token)).select_and_reserve(self.req(self.run, task))
        AutoPostExecutor._retry_or_fail(SimpleNamespace(store=self.store, _now=lambda: self.now),
                                        claim.task, 'selection', caught.exception, token)
        after = self.store.get_task(task.id)
        self.assertEqual((after.status, after.account_id, after.scheduled_at_utc),
                         ('retry_wait', task.account_id, task.scheduled_at_utc))
        self.assertIsNone(self.store.get_task_reservation(task.id))
        return caught.exception.retry_at

    def test_every_empty_slot_waits_and_resumes_even_after_another_channel_covered_the_title(self):
        self.source.materials['C1'] = [material('101', 'C1')]
        first, second, third = self.tasks
        self.selector(self.store).select_and_reserve(self.req(self.run, first))
        for task in (second, third):
            self.assertEqual(self.wait(task), self.now+timedelta(minutes=15))
        self.assertIsNone(self.store.claim_next_executable_task(worker_id='fixture', now=self.now,
                            lease_seconds=180, candidate_guard=lambda tid: tid == second.id))
        self.now += timedelta(minutes=15)
        self.source.materials['C1'].extend([material('102', 'C1', language='ja'), material('103', 'C1')])
        claim = self.store.claim_next_executable_task(worker_id='fixture', now=self.now,
                            lease_seconds=180, candidate_guard=lambda tid: tid == second.id)
        current = self.selector(_ClaimedSelectionStore(self.store, claim.reveal_claim_token()))
        current.select_and_reserve(self.req(self.run, second))
        self.assertEqual(self.store.get_task(second.id).material_id, '103')
        self.assertEqual(self.store.get_task(first.id).material_id, '101')
        self.assertTrue(current.select_and_reserve(self.req(self.run, second)).idempotent)
        self.assertEqual(self.wait(third), self.now+timedelta(minutes=15))

    def test_empty_catalog_is_rediscovered_and_expired_drama_is_never_filled(self):
        self.source.dramas = []
        self.wait(self.tasks[0])
        self.now += timedelta(hours=1)
        self.source.dramas = [drama('C1', deploy_time=self.anchor+3600), drama('C2', deploy_time=self.anchor+7200)]
        self.source.materials = {'C1': [material('101','C1')], 'C2': [material('201','C2')]}
        result = self.selector(self.store).select_and_reserve(self.req(self.run, self.tasks[1]))
        self.assertEqual(result.drama.content_id, 'C2')
        self.assertNotIn('C1', self.source.material_calls)
        self.now += timedelta(minutes=54)
        self.assertEqual(self.wait(self.tasks[0]), self.now+timedelta(minutes=6))
        self.now += timedelta(minutes=6)
        with self.assertRaises(NoEligibleMaterial) as closed:
            self.selector(self.store).select_and_reserve(self.req(self.run, self.tasks[2]))
        self.assertIn('x_dw_prelaunch_closed', closed.exception.rejection_counts)

    def test_day_boundary_expires_before_discovery_and_bound_task_is_unchanged(self):
        self.source.materials = {'C1': [material('101', 'C1')]}
        self.selector(self.store).select_and_reserve(self.req(self.run, self.tasks[0]))
        self.now += timedelta(days=1)
        self.source.drama_call = None
        for task in self.tasks[1:]:
            with self.assertRaises(NoEligibleMaterial):
                self.selector(self.store).select_and_reserve(self.req(self.run, task))
        self.assertIsNone(self.source.drama_call)
        result = self.selector(self.store).select_and_reserve(self.req(self.run, self.tasks[0]))
        self.assertTrue(result.idempotent)

    def test_release_during_validation_cannot_create_a_late_reservation(self):
        self.source.materials = {'C1': [material('101', 'C1')]}
        request_before_release = self.req(self.run, self.tasks[0])
        self.now += timedelta(hours=1)
        with self.assertRaises(fixture.XAutoPostStoreError) as crossed:
            self.selector(self.store).select_and_reserve(request_before_release)
        self.assertEqual(crossed.exception.code, 'x_dw_coverage_changed')
        self.assertIsNone(self.store.get_task_reservation(self.tasks[0].id))

    def test_pause_manual_and_other_templates_keep_original_outcomes(self):
        manual = self.run_slot('manual', 'manual')
        with self.assertRaises(NoEligibleMaterial):
            self.selector(self.store).select_and_reserve(self.req(manual, self.task(manual)))
        with patch('features.x_tag_publish.release_coverage.NEW_ACCOUNT_TEMPLATE_ID', self.template.id+1):
            with self.assertRaises(NoEligibleMaterial):
                self.selector(self.store).select_and_reserve(self.req(self.run, self.tasks[0]))
        self.store.set_template_enabled(self.template.id, False, expected_version=1)
        with self.assertRaises(NoEligibleMaterial) as paused:
            self.selector(self.store).select_and_reserve(self.req(self.run, self.tasks[0]))
        self.assertIn('x_dw_prelaunch_paused', paused.exception.rejection_counts)


class MidnightIncome(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            ATTACH ':memory:' AS x;
            CREATE TABLE x.income_scope(start,end,missing);
            INSERT INTO x.income_scope VALUES ('2026-12-01','2026-12-13','[]');
            CREATE TABLE x.counter_day(day,metric);
            INSERT INTO x.counter_day VALUES ('2026-12-11','views'),('2026-12-12','views'),('2026-12-13','views');
        """)
        from contextlib import nullcontext
        reading = patch('features.social_material_effects.data.reading',
                        side_effect=lambda *a: nullcontext((self.db, {'x': {'version': 'v'}})))
        reading.start()
        self.addCleanup(reading.stop)
        loader = patch('features.social_material_effects.selection.load', return_value=({}, {'x':'v'}, 'stamp'))
        self.loader = loader.start()
        self.addCleanup(loader.stop)

    def req(self, hour, automatic=True):
        rule = rules(metric_window_days=1, material_products=['Dramawave'],
                     drama={'social_top_percent':dict(metric='views',percent=50)},
                     material={'social_top_percent':dict(metric='revenue',percent=40)})
        when = datetime.fromisoformat('2026-12-14T00:04:00+08:00') + timedelta(hours=hour)
        return request(rule, wait_for_availability=automatic, now=when.astimezone(timezone.utc))

    def test_both_ranks_use_last_closed_observable_date(self):
        for hour, auto, day in ((0,True,'12'),(9,True,'13'),(0,False,'13')):
            with effects.scope(self.req(hour,auto)):
                dates = ('2026-12-'+day,)*2
                self.assertEqual([c.kwargs['dates'] for c in self.loader.call_args_list[-2:]], [dates, dates])
                self.assertEqual('policy' in effects.ACTIVE.get()['window'] and
                                 effects.ACTIVE.get()['window']['policy']=='x_closed_income_day_v1', auto)
        self.db.execute("UPDATE x.income_scope SET missing=?", (json.dumps(['2026-12-13']),))
        with effects.scope(self.req(10)):
            self.assertEqual(self.loader.call_args.kwargs['dates'], ('2026-12-12',)*2)

    def test_partial_counter_or_missing_income_is_retryable(self):
        for sql in ("DELETE FROM x.counter_day WHERE day='2026-12-11'", 'DELETE FROM x.income_scope'):
            self.db.execute(sql)
            with self.assertRaises(SelectionError) as error:
                with effects.scope(self.req(0)):
                    self.fail('unready data must not rank as zero')
            self.assertEqual(error.exception.status,503)
            self.db.rollback()
        self.loader.assert_not_called()
