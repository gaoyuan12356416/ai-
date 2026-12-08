import json
import sqlite3
import unittest
from tests import test_post_outcome_reconcile as fixture
from features.post_preflight_reconcile import inspect, reconcile, Review


class PreflightTests(unittest.TestCase):
    setUpBase = fixture.OutcomeTests.setUp
    insert = fixture.OutcomeTests.insert

    def setUp(self):
        self.setUpBase()
        self.db.executescript('''
          ALTER TABLE d.pipeline_job ADD COLUMN family;
          ALTER TABLE d.pipeline_job ADD COLUMN hold_reason;
          ALTER TABLE a.x_auto_task ADD COLUMN publish_attempt_count INTEGER DEFAULT 0;
          CREATE TABLE d.pipeline_media_gate(source_key,publish_at,phase,ticket,decision,retry_at,error);
          CREATE TABLE d.pipeline_cloud_intent(job_id INTEGER);
          CREATE TABLE d.pipeline_media_use(source_key,kind);
          CREATE TABLE pipeline_canonical_hold(source_key);
          CREATE TABLE pipeline_native_media_decision(source_key PRIMARY KEY,decision_id,kind,source_identity,producer_source_key,artifact_json,publish_at,status,reason);
          CREATE TABLE x_post_random_template_preparation(queue_id INTEGER);
          CREATE TABLE x_post_manual_run(id INTEGER,status,expected_count INTEGER,queued_count INTEGER,published_count INTEGER,failed_count INTEGER,unknown_count INTEGER,finished_at,updated_at,trigger_source,external_task_key,error_code,error_message);
          CREATE TABLE x_post_manual_preflight_failure(manual_run_id INTEGER);
          CREATE TABLE a.x_auto_event(run_id INTEGER,task_id INTEGER,event_type,from_status,to_status,message,details_json,created_at);
        ''')
        self.insert('x_post_queue', id=1, account_id=2, material_id='m', delivery_mode='direct', status='queued', manual_run_id=4)
        self.insert('x_post_manual_run', id=4, status='running', expected_count=1, queued_count=1, published_count=0,
                    failed_count=0, unknown_count=0, trigger_source='auto_template', external_task_key='x-auto-task-9')
        self.insert('a.x_auto_task', id=9, run_id=7, status='retry_wait', execution_queue_id=1, execution_run_id=4,
                    account_id=2, material_id='m', publish_id='', publish_url='', claim_token='', claim_worker='',
                    lease_expires_at_utc='', unknown_outcome=0, publish_attempt_count=0)
        self.insert('a.x_auto_run', id=7, status='running')
        self.insert('a.x_auto_material_ledger', task_id=9, last_task_status='retry_wait')
        for stage, jid in [('prepare', 10), ('publish', 11)]:
            self.insert('d.pipeline_job', id=jid, channel='x', family='queue', stage=stage, source_key='x:queue:1',
                        source_id='1', status='queued', source_status='queued', generation=0, node_id='', external_intent=0)
        decision = json.dumps(dict(kind='deadline_original', source_identity='frozen', producer_source_key=''))
        self.insert('d.pipeline_media_gate', source_key='x:queue:1', publish_at='2026-12-07T00:00:00Z', phase='pending',
                    ticket='ticket', decision=decision, retry_at='', error='x_account_suspended')
        self.insert('d.pipeline_media_use', source_key='x:queue:1', kind='original')
        self.insert('d.pipeline_media_use', source_key='x:queue:other', kind='original')

    def test_suspended_precheck_converges_queue_auto_run_and_ticket(self):
        self.assertEqual(len(reconcile(self.db)['excluded']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM x_post_queue').fetchone()[0], 'queued')
        result = reconcile(self.db, apply=True)
        self.assertEqual(result['review'], [])
        self.assertEqual(len(result['excluded']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM x_post_queue').fetchone()[0], 'cancelled')
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_task').fetchone()[0], 'skipped')
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_run').fetchone()[0], 'completed')
        self.assertEqual(self.db.execute('SELECT status FROM x_post_manual_run').fetchone()[0], 'failed_preflight')
        self.assertEqual(tuple(self.db.execute('SELECT phase,error FROM d.pipeline_media_gate').fetchone()), ('done', 'x_account_suspended'))
        self.assertEqual(tuple(self.db.execute('SELECT decision_id,status FROM pipeline_native_media_decision').fetchone()), ('ticket', 'skipped'))
        self.assertEqual(self.db.execute('SELECT source_key FROM d.pipeline_media_use').fetchone()[0], 'x:queue:other')
        self.assertEqual(reconcile(self.db, apply=True)['excluded'], [])
        self.assertEqual(self.db.execute('SELECT count(*) FROM x_post_publish_log').fetchone()[0], 0)

    def test_explicit_disabled_is_excluded_but_transient_error_retries(self):
        self.db.execute("UPDATE d.pipeline_media_gate SET error='x_account_disabled'")
        self.assertEqual(len(reconcile(self.db)['excluded']), 1)
        for error in ['x_upstream_error', 'x_account_verification_rejected', 'rate_limited', 'media_preflight_unavailable']:
            self.db.execute('UPDATE d.pipeline_media_gate SET error=?', (error,))
            self.assertEqual(reconcile(self.db)['excluded'], [])

    def test_receipt_claim_intent_and_real_resource_each_prevent_exclusion(self):
        cases = [
            ("INSERT INTO x_post_publish_log(queue_id,status,attempt_count) VALUES(1,'reserved',0)", 'DELETE FROM x_post_publish_log'),
            ("INSERT INTO pipeline_x_claim(source_key) VALUES('x:queue:1')", 'DELETE FROM pipeline_x_claim'),
            ('UPDATE d.pipeline_job SET external_intent=1 WHERE id=11', 'UPDATE d.pipeline_job SET external_intent=0'),
            ("INSERT INTO d.pipeline_resource(job_id,generation) VALUES(10,0)", 'DELETE FROM d.pipeline_resource'),
            ("UPDATE a.x_auto_task SET claim_token='active'", "UPDATE a.x_auto_task SET claim_token=''")]
        for change, undo in cases:
            self.db.execute(change)
            with self.assertRaises(Review): inspect(self.db, 1)
            self.db.execute(undo)

    def test_started_preparation_and_late_positive_receipt_are_kept(self):
        self.insert('x_post_random_template_preparation', queue_id=1)
        with self.assertRaises(Review): inspect(self.db, 1)
        self.db.execute('DELETE FROM x_post_random_template_preparation')
        self.insert('d.pipeline_publication', source_key='x:queue:1')
        with self.assertRaises(Review): inspect(self.db, 1)

    def test_partial_projection_recovers_from_saved_exclusion(self):
        self.assertEqual(len(reconcile(self.db, apply=True)['excluded']), 1)
        self.db.execute("UPDATE a.x_auto_task SET status='retry_wait'")
        self.assertEqual(len(reconcile(self.db, apply=True)['excluded']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_task').fetchone()[0], 'skipped')

    def test_auto_material_or_ticket_drift_is_not_accepted(self):
        self.db.execute("UPDATE a.x_auto_task SET material_id='other'")
        with self.assertRaises(Review): inspect(self.db, 1)

    def test_real_failures_keep_mixed_batch_status_after_last_skip(self):
        self.insert('a.x_auto_task', id=12, run_id=7, status='failed', unknown_outcome=0)
        self.assertEqual(len(reconcile(self.db, apply=True)['excluded']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_run').fetchone()[0], 'partial_failed')
