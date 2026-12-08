import tempfile
import unittest
from pathlib import Path

from features.fb_auto_posts.core import ActorScope, FBAutoPostStore


class ManualPlanHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = FBAutoPostStore(Path(tmp.name) / 'ledger.sqlite3')
        self.actor = ActorScope('user', 'Test', False, '248')
        with self.store.connect() as db:
            for template_id, owner in [(11, '248'), (12, '249')]:
                db.execute("""INSERT INTO fb_auto_template(id,name,status,owner_user_id,created_at_utc,updated_at_utc)
                              VALUES(?,'模板','enabled',?,'','')""", (template_id, owner))
                db.execute("""INSERT INTO fb_auto_template_version(template_id,version,config_json,config_sha256,created_at_utc)
                              VALUES(?,1,'{}','test','')""", (template_id,))
        self.plan = self.store.enqueue_manual_due_slot(11, self.actor, expected_template_version=1,
                                                      operation_id='history-fixture-01')

    def test_submit_and_retry_visible_without_a_run(self):
        history = self.store.list_runs(self.actor)
        self.assertEqual(history['items'], [])
        plan, = history['manual_plans']
        self.assertEqual(plan['manual_plan_id'], self.plan['due_slot_id'])
        self.assertEqual(plan['status'], 'pending')
        claimed = self.store.claim_due_slot('worker')
        self.assertEqual(self.store.list_runs(self.actor)['manual_plans'][0]['status'], 'preparing')
        self.store.defer_due_slot(claimed['id'], 'fb_auto_catalog_refresh_pending')
        waiting, = self.store.list_runs(self.actor)['manual_plans']
        self.assertEqual(waiting['error_code'], 'fb_auto_catalog_refresh_pending')
        self.assertTrue(waiting['available_at_utc'])

    def test_run_visible_once_even_before_due_slot_is_updated(self):
        with self.store.connect() as db:
            db.execute("""INSERT INTO fb_auto_run(template_id,template_version,trigger_type,slot_key,status,
                          created_at_utc,config_json) SELECT template_id,template_version,trigger_type,slot_key,
                          'completed','2026-12-09T01:00:00Z','{}' FROM fb_auto_due_slot""")
        history = self.store.list_runs(self.actor)
        self.assertEqual(history['manual_plan_total'], 0)
        run, = history['items']
        self.assertEqual(run['manual_plan_id'], self.plan['due_slot_id'])
        self.assertTrue(run['submitted_at_utc'])

    def test_scope_terminal_plans_and_pagination(self):
        other = ActorScope('other','Other',False,'249')
        self.store.enqueue_manual_due_slot(12,other,expected_template_version=1,operation_id='history-fixture-02')
        second = self.store.enqueue_manual_due_slot(11,self.actor,expected_template_version=1,operation_id='history-fixture-03')
        with self.store.connect() as db:
            db.execute("UPDATE fb_auto_due_slot SET status='failed',error_code='fb_auto_manual_template_disabled' WHERE id=?",
                       (second['due_slot_id'],))
        first_page = self.store.list_runs(self.actor, limit=1)
        self.assertEqual(first_page['manual_plan_total'],2)
        self.assertEqual(first_page['manual_plans'][0]['status'],'failed')
        next_page = self.store.list_runs(self.actor, limit=1, offset=1)
        self.assertEqual(next_page['manual_plans'][0]['manual_plan_id'],self.plan['due_slot_id'])
        self.assertEqual([p['template_id'] for p in self.store.list_runs(other)['manual_plans']],[12])
