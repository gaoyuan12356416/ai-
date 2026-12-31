"""No calls to live publishing, file downloads, or material grants."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

import test_dw_x_coverage as dw
from scripts.test_x_auto_post_selector import material, drama
from features.x_auto_posts import prelaunch_accounts as accounts
from features.x_tag_publish import release_coverage as coverage
from features.x_tag_publish.selection import fill_release_durations


class Metadata(TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        self.now = datetime(2026, 12, 31, 8, tzinfo=timezone.utc)
        self.d = drama('A', deploy_time=int(self.now.timestamp())+3600)
        self.ctx = {}
        self.req = NS(release_anchor=1, template_id=coverage.NEW_ACCOUNT_TEMPLATE_ID,
                      now=self.now, language='en')

    def test_recover_only_verified_empty_rows_in_scope_and_keep_original_key(self):
        for language in ('ja','ko','de','es','en','fr'):
            self.req.language = language
            missing = replace(material('101','A',duration=0,language=language),
                              media_url='http://media.example.test/101.mp4')
            skipped = [replace(missing,content_id='B'), replace(missing,is_delete=1),
                       replace(missing,language='tr'),replace(missing,data_source=102),
                       replace(missing,video_duration=Decimal(100)),
                       replace(missing,product='Drama-社媒专用素材')]
            with patch('features.material_duration.probe_once', side_effect=lambda m,u,fn:fn(u)) as call, \
                    patch('features.x_posts.source_duration.probe_source_metadata_duration',
                          return_value=598.5) as probe:
                result = fill_release_durations(self.req, self.d, skipped+[missing], self.ctx)
                self.assertEqual(result[:-1], skipped)
                self.assertEqual(result[-1].video_duration,Decimal('598.5'))
                self.assertEqual(call.call_args.args[1],missing.media_url)
                probe.assert_called_once_with('https://media.example.test/101.mp4',
                                              deadline=self.ctx['duration_deadline'])
                self.assertEqual(missing.video_duration,0)

    def test_deadline_scoped_to_selection_and_no_probe_outside_it(self):
        empty = [material('201','A',duration=0)]
        with patch('features.material_duration.probe_once', return_value=None) as call:
            self.assertEqual(fill_release_durations(self.req,self.d,empty,self.ctx),empty)
            self.assertEqual(fill_release_durations(self.req,self.d,empty,dict(duration_deadline=0)),empty)
            self.req.release_anchor = None
            self.assertIs(fill_release_durations(self.req,self.d,empty,{}),empty)
            self.req.release_anchor = 1
            self.req.template_id = 22
            self.assertIs(fill_release_durations(self.req,self.d,empty,{}),empty)
            call.assert_called_once()


class Allocation(TestCase):
    selector, run_slot, task, req = dw.Prelaunch.selector, dw.Prelaunch.run_slot, dw.Prelaunch.task, dw.Prelaunch.req

    def setUp(self):
        dw.AllPrelaunchSlots.setUp(self)
        self.source.materials = {'C1':[material('101','C1'),material('102','C1')]}
        self.source.dramas = [drama(c,deploy_time=self.anchor+7200) for c in ('C1','C2')]
        self.choose(self.run,self.tasks[0])

    def choose(self, run, task):
        return self.selector(self.store).select_and_reserve(self.req(run,task))

    def test_final_hour_prefers_new_title_then_allows_covered_title(self):
        self.now += timedelta(seconds=3599)
        with self.assertRaises(coverage.WaitForRelease):
            self.choose(self.run,self.tasks[-1])
        self.now += timedelta(seconds=1)
        self.choose(self.run,self.tasks[-1])
        frozen = self.store.get_task(self.tasks[-1].id)
        self.assertEqual(frozen.material_id,'102')
        self.assertTrue(frozen.selection['release_coverage']['final_hour_fallback'])
        self.assertEqual(self.store.get_task(self.tasks[0].id).material_id,'101')

    def test_real_first_choices_stay_first(self):
        self.now += timedelta(seconds=3601)
        self.source.materials['C2']=[material('201','C2')]
        self.choose(self.run,self.tasks[-1])
        task = self.store.get_task(self.tasks[-1].id)
        self.assertEqual(task.material_id,'201')
        self.assertFalse(task.selection['release_coverage']['final_hour_fallback'])

    def test_different_time_cannot_take_a_protected_slot(self):
        self.now += timedelta(seconds=3700)
        self.source.dramas[1]=drama('C2',deploy_time=self.anchor+10800)
        with self.assertRaises(coverage.WaitForRelease):
            self.choose(self.run,self.tasks[-1])

    def test_other_run_empty_peer_before_repeat_then_capacity_is_not_lost(self):
        other = self.run_slot('other','auto')
        repeat = self.task(other,'100')
        with self.assertRaises(coverage.WaitForRelease):
            self.choose(other,repeat)
        with self.store._reader() as c:
            sql, params = accounts.order(c, self.template.id, self.run.shanghai_date, self.now)
            self.assertTrue(sql)
            self.assertIn(str(repeat.id),params[0])
        self.source.dramas = self.source.dramas[:1]
        with self.store._transaction() as c:
            c.execute("update x_auto_task set status='retry_wait',claim_phase='selection',"
                      "error_code='x_dw_prelaunch_wait',next_attempt_at_utc=? where account_id<>'100'",
                      ((self.now+timedelta(minutes=15)).isoformat(),))
        self.choose(other,repeat)
        self.assertEqual(self.store.get_task(repeat.id).material_id,'102')

    def test_another_release_is_not_a_repeat(self):
        other = self.run_slot('afternoon','auto')
        task = self.task(other,'100')
        self.source.dramas[1] = drama('C2',deploy_time=self.anchor+14400)
        self.source.materials['C2']=[material('201','C2')]
        self.choose(other,task)
        row=self.store.get_task(task.id)
        self.assertEqual(row.material_id,'201')
        self.assertTrue(row.selection['release_coverage']['first_at_release'])

    def test_atomic_recheck_prevents_parallel_first_grants(self):
        other = self.run_slot('concurrent','auto')
        task = self.task(other,'100')
        first = self.store.get_task(self.tasks[0].id)
        with self.assertRaises(dw.fixture.XAutoPostStoreError) as failure:
            self.store.reserve_material(task.id,material_id='201',content_id='C2',
                selection_snapshot=first.selection,series_code='S-C2')
        self.assertEqual(failure.exception.code,'x_dw_coverage_changed')
        self.assertIsNone(self.store.get_task_reservation(task.id))

    def test_four_runs_share_one_hold_and_keep_the_existing_binding(self):
        original = self.store.get_task(self.tasks[0].id)
        other = [self.run_slot('peer-'+str(i),'auto') for i in range(3)]
        extra = [self.task(run,str(103+i)) for i,run in enumerate(other)]
        self.source.materials['C1'].extend(material(str(i),'C1') for i in (103,104,105))
        for left, (run,task) in enumerate([(self.run,self.tasks[-1]), (other[0],extra[0]),
                                          (other[1],extra[1]), (self.run,self.tasks[1])]):
            self.choose(run,task)
            snapshot = self.store.get_task(task.id).selection['release_coverage']
            self.assertEqual((snapshot['shared_slots'],snapshot['held_slots']), (5-left,1))
            self.assertFalse(snapshot['final_hour_fallback'])
        with self.assertRaises(coverage.WaitForRelease):
            self.choose(other[-1],extra[-1])
        self.source.materials['C2'] = [material('201','C2')]
        self.choose(other[-1],extra[-1])
        self.assertEqual(self.store.get_task(extra[-1].id).material_id,'201')
        self.assertEqual(self.store.get_task(original.id), original)

    def test_last_spare_disappears_between_ranking_and_grant(self):
        self.choose(self.run,self.tasks[1])
        previous = self.store.get_task(self.tasks[1].id)
        with self.assertRaises(dw.fixture.XAutoPostStoreError) as changed:
            self.store.reserve_material(self.tasks[-1].id,material_id='103',content_id='C1',
                selection_snapshot=previous.selection,series_code='S-C1')
        self.assertEqual(changed.exception.code,'x_dw_coverage_changed')
        self.assertIsNone(self.store.get_task_reservation(self.tasks[-1].id))

    def test_other_language_manual_and_receipt_slots_cannot_fund_a_repeat(self):
        manual = self.run_slot('foreign','manual')
        self.task(manual,'107')
        with self.store._transaction() as c:
            c.execute("UPDATE x_auto_task SET language='ja' WHERE id=?", (self.tasks[-1].id,))
        with self.assertRaises(coverage.WaitForRelease):
            self.choose(self.run,self.tasks[1])
        with self.store._transaction() as c:
            c.execute("UPDATE x_auto_task SET language='en',status='retry_wait',claim_phase='reconcile' "
                      "WHERE id=?", (self.tasks[-1].id,))
        with self.assertRaises(coverage.WaitForRelease):
            self.choose(self.run,self.tasks[1])

    def test_same_content_at_another_release_still_needs_coverage(self):
        with self.store._reader() as c:
            done, prior, free = accounts.shared_slots(c, self.run.id,'en',{'C1':self.anchor+9000})
        self.assertEqual((done,prior,free), (set(),set(),[t.id for t in self.tasks[1:]]))

    def test_hold_repeats_before_first_turn_of_a_later_account(self):
        other = self.run_slot('other-batch','auto')
        repeat = self.task(other,'100')
        empty = self.task(other,'103')
        with self.store._reader() as c:
            done, prior, free = accounts.shared_slots(c,other.id,'en',{'C1':self.anchor+7200})
        self.assertEqual((done,prior,free[-1]),(set(),{'C1'},repeat.id))
        self.choose(other,empty)
        self.assertEqual(self.store.get_task(empty.id).material_id,'102')
