"""Isolated planner/HTTP tests, no production credentials, media or publisher."""
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from features.fb_auto_posts import candidate_pool
from features.fb_auto_posts.core import ActorScope, FBAutoPostStore, StoreError
from features.fb_auto_posts.history import history_page
from features.fb_auto_posts.repositories import RepositoryError
from features.fb_auto_posts.service import Handler, Runtime
from scripts.test_fb_auto_validation import payload
from scripts.test_fb_target_midnight import Pages, Materials


class CandidateQueueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = datetime(2026, 12, 14, 3, tzinfo=timezone.utc)
        self.store = FBAutoPostStore(Path(folder.name)/'test.db', now_fn=lambda: self.now)
        self.actor = ActorScope('test', 'Test', False, '248')
        self.tid = self.store.create_template(payload(), self.actor, {'app_id': '1479'})['id']
        self.materials = Materials()
        self.query = Mock(return_value=[dict(content_id='drama2', language='en')])
        self.materials.mysql = SimpleNamespace(select=self.query, schema='fixture')
        self.runtime = Runtime(self.store, Pages(), self.materials, SimpleNamespace(live_enabled=True),
                               SimpleNamespace(), 'fixture')
        self.request = dict(candidate_pool=dict(kind='drama', id_type='resource_id', ids=['CODE1', 'CODE1']),
                            expected_version=1, operation_id='fixture-operation')
        self.material_request = dict(self.request, candidate_pool=dict(kind='material', ids=['503']),
                                     operation_id='material-operation')

    def submit(self, request=None):
        return candidate_pool.publish(self.runtime, self.tid, self.actor, request or self.request)

    def history(self, plan_id, actor=None):
        return history_page(self.store, actor or self.actor, {'view':['batches'], 'plan_id':[str(plan_id)],
                            'trigger_type':['manual'], 'template_id':[str(self.tid)]}, StoreError)['items']

    def test_http_accepts_maximum_pool_without_page_or_catalog_reads(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), type('TestHandler', (Handler,), {'runtime':self.runtime}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for kind, request in [('drama', self.request), ('material', self.material_request)]:
            pool = dict(request['candidate_pool'], ids=[str(i+1) for i in range(200)])
            data = dict(request, _actor=vars(self.actor), candidate_pool=pool)
            self.runtime.pages = Mock()
            client = HTTPConnection(*server.server_address, timeout=5)
            client.request('POST', '/api/admin/fb-auto-publish/templates/1/run-now',
                           json.dumps(data), {'Authorization':'Bearer fixture'})
            response = client.getresponse()
            receipt = json.loads(response.read())
            client.close()
            self.assertEqual(response.status, 202, receipt)
            self.assertEqual(receipt['operation_id'], data['operation_id'])
            self.assertIsNone(receipt['run_id'])
            self.assertFalse(self.runtime.pages.mock_calls)
            self.query.assert_not_called()
            plan, = self.history(receipt['due_slot_id'])
            self.assertEqual((plan['candidate_kind'], plan['display_status']), (kind,'awaiting_selection'))
            self.assertNotIn('candidate_json', plan)
            self.assertEqual(self.history(receipt['due_slot_id'], ActorScope('x','x',False,'249')), [])

    def test_disabled_schedule_save_restart_and_duplicate_only_freeze_one_run(self):
        with ThreadPoolExecutor(4) as pool:
            receipts = list(pool.map(self.submit, [None]*4))
        self.assertEqual(sum(not r['idempotent'] for r in receipts), 1)
        plan_id, = {r['due_slot_id'] for r in receipts}
        self.store.update_template(self.tid, dict(payload(), name='New version'), self.actor, 1)
        self.runtime.store = FBAutoPostStore(self.store.path, now_fn=lambda:self.now)
        result = self.runtime.plan_next('worker')
        self.assertEqual(result['status'], 'prepared', result)
        run, = self.history(plan_id)
        self.assertEqual((run['id'],run['template_version'],run['candidate_kind']),(result['run_id'],1,'drama'))
        with self.store.connect() as db:
            cfg = json.loads(db.execute('SELECT config_json FROM fb_auto_run').fetchone()[0])
            self.assertEqual(cfg['name'], payload()['name'])
            self.assertTrue(cfg['explicit_publish_independent'])
            self.assertEqual(cfg['hit_drama_publish']['request']['candidate_pool']['ids'], ['CODE1'])
            self.assertEqual([r[0] for r in db.execute('SELECT material_id FROM fb_auto_task')], ['503','503'])
        self.assertEqual(self.submit()['run_id'], result['run_id'])
        self.query.assert_called_once()

    @patch('features.moboreels_hit.institution_id', return_value='fixture')
    def test_mobo_resource_lookup_uses_frozen_catalog_only_in_worker(self, institution):
        raw = dict(payload(), message_template='{{m_url}}', material_products=['Moboreels'])
        self.tid = self.store.create_template(raw, self.actor, {'app_id':'1479'})['id']
        self.query.return_value = [dict(story_id='drama2', lang_id=3)]
        self.submit()
        institution.assert_not_called()
        self.query.assert_not_called()
        self.store.update_template(self.tid, payload(), self.actor, 1)
        self.assertEqual(self.runtime.plan_next('worker')['status'], 'prepared')
        institution.assert_called_once()
        self.assertIn('cdreader_koc_drama', self.query.call_args[0][0])
        with self.store.connect() as db:
            cfg = json.loads(db.execute('SELECT config_json FROM fb_auto_run').fetchone()[0])
            self.assertEqual(cfg['hit_drama_publish']['catalog'], 'moboreels')
            self.assertEqual([r[0] for r in db.execute('SELECT material_id FROM fb_auto_task')], ['503','503'])

    def test_material_filter_survives_schedule_disable(self):
        self.store.set_template_status(self.tid, True, self.actor, 1)
        self.store.enqueue_manual_due_slot(self.tid, self.actor, expected_template_version=1,
                                           operation_id='ordinary-manual-plan')
        pid = self.submit(self.material_request)['due_slot_id']
        self.store.set_template_status(self.tid, False, self.actor, 1)
        self.query.return_value = [dict(material_id='503',product='Dramawave',content_id='drama2')]
        self.assertEqual(self.runtime.plan_next('worker')['status'], 'prepared')
        self.assertEqual(self.history(pid)[0]['candidate_kind'], 'material')
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT status FROM fb_auto_due_slot WHERE candidate_json IS NULL").fetchone()[0], 'failed')
            self.assertEqual([r[0] for r in db.execute('SELECT material_id FROM fb_auto_task')], ['503','503'])

    def test_preflight_failure_is_terminal_and_following_plan_continues(self):
        pid = self.submit()['due_slot_id']
        self.submit(dict(self.request, operation_id='another-operation'))
        self.query.side_effect = [[], [dict(content_id='drama2',language='en')]]
        self.assertEqual(self.runtime.plan_next('a')['status'], 'failed')
        error, = self.history(pid)
        self.assertEqual(error['error_code'], 'candidate_pool_invalid')
        self.assertIn('资源 ID', error['error_message'])
        self.assertEqual(self.submit()['status'], 'failed')
        self.assertEqual(self.runtime.plan_next('a')['status'], 'prepared')

    def test_rejects_invalid_scope_version_gate_and_conflicting_replay(self):
        with self.assertRaises(StoreError):
            candidate_pool.publish(self.runtime,self.tid,ActorScope('x','x',False,'999'),self.request)
        for data in [dict(self.request,expected_version=2),dict(self.request,candidate_pool={}),
                     dict(self.request,operation_id=12345678)]:
            with self.assertRaises(StoreError):
                self.submit(data)
        self.runtime.executor.live_enabled = False
        with self.assertRaises(StoreError):
            self.submit()
        self.runtime.executor.live_enabled = True
        self.submit()
        with self.assertRaises(StoreError) as exc:
            self.submit(dict(self.material_request,operation_id=self.request['operation_id']))
        self.assertEqual(exc.exception.code,'candidate_pool_operation_conflict')
        self.query.assert_not_called()

    def test_deleted_template_and_expired_worker_cannot_create_run(self):
        pid = self.submit()['due_slot_id']
        due = self.store.claim_due_slot('A', 5)
        self.assertEqual(self.history(pid)[0]['display_status'],'selecting')
        self.now += timedelta(seconds=6)
        self.store.claim_due_slot('B', 10)
        with self.assertRaises(StoreError) as caught:
            candidate_pool.plan(self.runtime, due)
        self.assertEqual(caught.exception.code,'fb_auto_due_slot_lease_superseded')
        self.store.delete_template(self.tid, self.actor, 1)
        self.assertEqual(self.history(pid)[0]['status'],'cancelled')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM fb_auto_run').fetchone()[0], 0)

    def test_restart_after_run_commit_reconciles_without_reselecting(self):
        pid = self.submit()['due_slot_id']
        due = self.store.claim_due_slot('A', 1200)
        run = candidate_pool.plan(self.runtime, due)
        self.assertEqual(self.submit()['run_id'],run['run_id'])
        self.now += timedelta(seconds=1201)
        self.assertEqual(self.runtime.plan_next('B')['run_id'],run['run_id'])
        self.query.assert_called_once()
        self.assertEqual(len(self.history(pid)),1)
        with self.store.connect() as db:
            db.execute('DELETE FROM fb_auto_due_slot')
        legacy = self.submit()
        self.assertEqual(legacy['run_id'],run['run_id'])
        self.assertNotIn('due_slot_id',legacy)

    def test_temporary_catalog_wait_reuses_the_same_plan(self):
        pid = self.submit()['due_slot_id']
        self.query.side_effect = [RepositoryError('fb_auto_catalog_refresh_pending','等待刷新',409),
                                  [dict(content_id='drama2', language='en')]]
        self.assertEqual(self.runtime.plan_next('A')['status'],'deferred')
        self.assertEqual(self.history(pid)[0]['status'],'pending')
        self.now += timedelta(seconds=61)
        self.assertEqual(self.runtime.plan_next('B')['due_slot_id'],pid)
        self.assertEqual(self.history(pid)[0]['candidate_kind'],'drama')


if __name__ == '__main__':
    unittest.main()
