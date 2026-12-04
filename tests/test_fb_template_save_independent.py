"""Editing configuration must not cancel, rewrite or pause accepted FB work."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from features.fb_auto_posts.core import ActorScope, FBAutoPostStore, StoreError
from features.fb_auto_posts.service import Runtime
from scripts.test_fb_auto_validation import payload
from scripts.test_fb_target_midnight import Pages, Materials


PREPARED = dict(media_url='https://cdn.example/prepared.mp4', sha256='a'*64,
                size_bytes=10, duration_seconds=30, profile='test')


class IndependentSaveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = datetime(2026, 12, 4, 4, tzinfo=timezone.utc)
        self.store = FBAutoPostStore(Path(tmp.name)/'fb.sqlite3', now_fn=lambda:self.now)
        self.actor = ActorScope('owner','Owner',False,'248')
        self.tid = self.store.create_template(payload(),self.actor)['id']
        self.store.set_template_status(self.tid,True,self.actor,1)
        self.pages,self.materials = Pages(),Materials()

    def run_fixture(self):
        return self.store.create_run(self.tid,'manual:fixture','manual',self.actor,self.pages,self.materials)['run_id']

    def rows(self, table):
        with self.store.connect() as conn:
            return [dict(r) for r in conn.execute('SELECT * FROM '+table+' ORDER BY rowid')]

    def save(self, **changes):
        return self.store.update_template(self.tid,dict(payload(),name='New config',message_template='New caption',**changes),self.actor,1)

    def runtime(self):
        return Runtime(self.store,self.pages,self.materials,SimpleNamespace(live_enabled=True),Mock(),'fixture')

    def test_disabled_save_does_not_enable_and_uses_current_switch(self):
        # The form was opened while enabled; a separate toggle took effect first.
        self.store.set_template_status(self.tid,False,self.actor,1)
        self.assertEqual(self.save()['status'],'disabled')

    def test_running_and_unknown_receipts_remain_byte_for_byte(self):
        self.run_fixture()
        first,second = self.rows('fb_auto_task')
        self.store.claim_prepare_next('prepare',task_id=first['id'])
        self.store.complete_prepare(first['id'],PREPARED)
        running = self.store.claim_next('publisher',task_id=first['id'])
        self.assertEqual(running['status'],'running')
        with self.store.connect() as conn:
            conn.execute("UPDATE fb_auto_task SET status='unknown',unknown_outcome=1,graph_post_id='original-receipt' WHERE id=?",(second['id'],))
        self.store.record_attempt(second['id'],1,credential_id='fixture',fb_user_id='fixture',result_kind='unknown')
        before = {t:self.rows(t) for t in ('fb_auto_task','fb_auto_run','fb_auto_run_page','fb_auto_publish_attempt','fb_auto_template_version')}
        self.assertEqual(self.save()['status'],'enabled')
        for table in ('fb_auto_task','fb_auto_run','fb_auto_run_page','fb_auto_publish_attempt'):
            self.assertEqual(self.rows(table),before[table])
        self.assertEqual(self.rows('fb_auto_template_version')[0],before['fb_auto_template_version'][0])
        self.assertIsNone(self.store.claim_next('other',task_id=second['id']))
        with self.assertRaises(StoreError):
            self.store.set_template_status(self.tid,False,self.actor,2)
        settled = self.store.complete_submitted_with_attempt(first['id'],1,credential_id='fixture',fb_user_id='fixture',graph_post_id='receipt-after-save')
        self.assertEqual(settled['status'],'submitted')

    def test_planned_old_version_can_prepare_and_publish_with_frozen_config(self):
        self.run_fixture()
        before = self.rows('fb_auto_task')
        self.save(video_template='original')
        self.assertEqual(self.rows('fb_auto_task'),before)
        task = self.store.claim_prepare_next('prepare')
        self.assertEqual(task['template_version'],1)
        self.assertEqual(task['video_template'],before[0]['video_template'])
        self.store.complete_prepare(task['id'],PREPARED)
        ready = self.store.claim_next('publisher',task_id=task['id'])
        self.assertEqual(ready['template_version'],1)
        self.assertEqual(ready['message_text'],before[0]['message_text'])
        self.assertEqual(json.loads(self.rows('fb_auto_run')[0]['config_json'])['name'],payload()['name'])

    def test_edit_during_prepare_keeps_completion_and_retry(self):
        self.run_fixture()
        first,second = self.rows('fb_auto_task')
        self.store.claim_prepare_next('prepare',task_id=first['id'])
        self.store.claim_prepare_next('prepare',task_id=second['id'])
        self.save()
        self.assertEqual(self.store.complete_prepare(first['id'],PREPARED)['status'],'ready')
        self.assertEqual(self.store.defer_prepare(second['id'],'busy','GPU busy')['status'],'planned')
        self.now += timedelta(minutes=6)
        self.assertEqual(self.store.claim_prepare_next('retry',task_id=second['id'])['template_version'],1)

    def test_ready_task_survives_edit_and_publisher_sweep(self):
        self.run_fixture()
        task = self.store.claim_prepare_next('prepare')
        self.store.complete_prepare(task['id'],PREPARED)
        self.save()
        self.assertEqual(self.store.claim_next('publisher')['id'],task['id'])

    def test_accepted_manual_slot_uses_original_config_then_new_request_uses_new(self):
        old = self.store.enqueue_manual_due_slot(self.tid,self.actor,expected_template_version=1,operation_id='manual-before-edit')
        self.save()
        result = self.runtime().plan_next('planner')
        self.assertEqual(self.rows('fb_auto_due_slot')[0]['status'],'prepared')
        run = self.rows('fb_auto_run')[0]
        self.assertEqual((run['id'],run['template_version']),(result['run_id'],1))
        self.assertEqual(json.loads(run['config_json'])['name'],payload()['name'])
        new = self.store.enqueue_manual_due_slot(self.tid,self.actor,expected_template_version=2,operation_id='manual-after-edit')
        self.assertNotEqual(new['due_slot_id'],old['due_slot_id'])
        self.assertEqual(self.rows('fb_auto_due_slot')[-1]['template_version'],2)
        self.runtime().plan_next('planner')
        new_run = self.rows('fb_auto_run')[-1]
        self.assertEqual(new_run['template_version'],2)
        self.assertEqual(json.loads(new_run['config_json'])['name'],'New config')

    def test_edit_during_automatic_selection_preserves_claim_and_completion(self):
        stamp = self.now.isoformat(timespec='seconds')
        with self.store.connect() as conn:
            conn.execute("INSERT INTO fb_auto_due_slot(template_id,template_version,slot_key,planned_publish_at_utc,status,created_at_utc,updated_at_utc) VALUES(?,1,'auto:fixture',?,'pending',?,?)",(self.tid,stamp,stamp,stamp))
        due = self.store.claim_due_slot('planner')
        self.save()
        result = self.store.create_run(self.tid,due['slot_key'],'auto',self.actor,self.pages,self.materials,
            planned_publish_at_utc=due['planned_publish_at_utc'],expected_template_version=due['template_version'],
            expected_due_id=due['id'],expected_due_lease_owner=due['lease_owner'],expected_due_lease_expires_at_utc=due['lease_expires_at_utc'])
        self.assertTrue(self.store.complete_due_slot(due['id'],run_id=result['run_id']))
        self.assertEqual(self.rows('fb_auto_due_slot')[0]['status'],'prepared')
        self.assertEqual(self.rows('fb_auto_run')[0]['template_version'],1)

    def test_expired_selection_lease_can_reclaim_its_frozen_version(self):
        self.store.enqueue_manual_due_slot(self.tid,self.actor,expected_template_version=1,operation_id='manual-lease-edit')
        first = self.store.claim_due_slot('old',lease_seconds=30)
        self.save()
        self.now += timedelta(seconds=31)
        second = self.store.claim_due_slot('new')
        self.assertEqual((second['id'],second['template_version']),(first['id'],1))
        self.assertFalse(self.store.complete_due_slot(first['id'],run_id=123,expected_lease_owner=first['lease_owner'],expected_lease_expires_at_utc=first['lease_expires_at_utc']))


if __name__ == '__main__':
    unittest.main()
