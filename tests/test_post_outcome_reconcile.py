import json
import sqlite3
import unittest
from features.post_outcome_reconcile import inspect_fb, inspect_x, project, reconcile, Review


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("ATTACH DATABASE ':memory:' AS d")
        self.db.execute("ATTACH DATABASE ':memory:' AS a")
        self.db.executescript('''
        CREATE TABLE d.pipeline_job(id INTEGER PRIMARY KEY,source_key,source_id,channel,stage,status,generation INTEGER,node_id,claim_hash,external_intent INTEGER,error_code,error_message,canonical_receipt,source_status,updated_at,finished_at);
        CREATE TABLE d.pipeline_claim_history(job_id INTEGER,generation INTEGER,node_id,claim_hash);
        CREATE TABLE d.pipeline_delivery(delivery_id,job_id INTEGER,generation INTEGER,claim_hash,request_sha256,response_json);
        CREATE TABLE d.pipeline_operation(operation_id,job_id INTEGER,generation INTEGER,operation,request_sha256);
        CREATE TABLE d.pipeline_publication(source_key);
        CREATE TABLE d.pipeline_receipt(job_id INTEGER);
        CREATE TABLE d.pipeline_checkpoint(job_id INTEGER,phase);
        CREATE TABLE d.pipeline_resource(resource_key,job_id INTEGER,generation INTEGER,quarantined INTEGER,legacy INTEGER);
        CREATE TABLE d.pipeline_event(id INTEGER PRIMARY KEY,job_id INTEGER,event_type,details_json,created_at);
        CREATE TABLE fb_auto_task(id INTEGER PRIMARY KEY,run_id INTEGER,status,graph_post_id,unknown_outcome INTEGER,lease_owner,lease_expires_at_utc,error_code,error_message,completed_at_utc,next_reconcile_at_utc);
        CREATE TABLE fb_auto_publish_attempt(task_id INTEGER);
        CREATE TABLE fb_auto_publish_ledger(task_id INTEGER,graph_post_id,definite_attempts INTEGER,status,unknown_outcome INTEGER,error_code,updated_at_utc);
        CREATE TABLE pipeline_fb_operation(source_key);
        CREATE TABLE pipeline_fb_claim(source_key,stage,receipt_json);
        CREATE TABLE fb_auto_run(id INTEGER,status,completed_at_utc);
        CREATE TABLE fb_auto_mobo_wait(run_id INTEGER);
        CREATE TABLE x_post_queue(id INTEGER,account_id INTEGER,material_id,delivery_mode,status,run_id INTEGER,catchup_run_id INTEGER,schedule_run_id INTEGER,manual_run_id INTEGER,updated_at);
        CREATE TABLE x_post_publish_log(id INTEGER,queue_id INTEGER,account_id INTEGER,status,attempt_count INTEGER,unknown_outcome INTEGER,x_post_id,x_post_url,x_media_id,published_at,error_code,error_message,updated_at);
        CREATE TABLE x_post_repost_ledger(queue_id INTEGER);
        CREATE TABLE pipeline_x_operation(operation_id,source_key,generation INTEGER,operation,request_sha256);
        CREATE TABLE pipeline_x_checkpoint(source_key,phase);
        CREATE TABLE pipeline_x_claim(source_key,stage,generation INTEGER,queue_id INTEGER,log_id INTEGER);
        CREATE TABLE a.x_auto_task(id INTEGER,run_id INTEGER,status,execution_queue_id INTEGER,execution_run_id INTEGER,execution_log_id INTEGER,account_id INTEGER,material_id,publish_id,publish_url,claim_token,claim_worker,lease_expires_at_utc,unknown_outcome INTEGER,error_code,error_message,claim_phase,next_attempt_at_utc,updated_at,finished_at_utc);
        CREATE TABLE a.x_auto_material_ledger(task_id INTEGER,last_task_status,updated_at);
        CREATE TABLE a.x_auto_run(id INTEGER,status,updated_at,finished_at_utc,error_code TEXT DEFAULT '',error_message TEXT DEFAULT '');
        ''')
        self.db.execute('ALTER TABLE d.pipeline_job ADD COLUMN started_at TEXT DEFAULT ""')

    def insert(self, table, **data):
        self.db.execute('INSERT INTO ' + table + '(' + ','.join(data) + ') VALUES(' + ','.join('?' for _ in data) + ')', tuple(data.values()))

    def job(self, channel='x', key='x:queue:1', intent=1):
        self.insert('d.pipeline_job', id=10, source_key=key, source_id='1', channel=channel, stage='publish', status='unknown', generation=2,
                    node_id='node', claim_hash='claim2', external_intent=intent, error_code='interrupted', finished_at='')
        for gen in (1, 2):
            self.insert('d.pipeline_claim_history', job_id=10, generation=gen, node_id='node', claim_hash='claim' + str(gen))
        self.insert('d.pipeline_delivery', delivery_id='failure', job_id=10, generation=2, claim_hash='claim2', request_sha256='body', response_json='{"accepted":true,"status":"unknown"}')
        self.insert('d.pipeline_resource', resource_key='account:1', job_id=10, generation=2, quarantined=1, legacy=0)
        self.insert('d.pipeline_resource', resource_key='account:other', job_id=11, generation=2, quarantined=1, legacy=0)

    def fb(self):
        self.job('fb', 'fb:auto:1', 0)
        self.insert('fb_auto_task', id=1, run_id=1, status='unknown', graph_post_id='', unknown_outcome=1, lease_owner='old', lease_expires_at_utc='2099-01-01T00:00:00Z')
        self.insert('fb_auto_run', id=1, status='attention_required')

    def x(self):
        self.job()
        self.insert('x_post_queue', id=1, account_id=1, material_id='m', delivery_mode='direct', status='failed')
        self.insert('x_post_publish_log', id=20, queue_id=1, account_id=1, status='failed', attempt_count=1, unknown_outcome=1, x_post_id='', x_post_url='', published_at='', x_media_id='media123', error_code='coordinator_operation_failed')
        self.insert('pipeline_x_claim', source_key='x:queue:1', stage='publish', generation=2, queue_id=1, log_id=20)
        self.operation('op2', 'x:POST:/2/media/upload/initialize', 2)
        self.insert('pipeline_x_checkpoint', source_key='x:queue:1', phase='x_media_initialized')
        self.insert('d.pipeline_checkpoint', job_id=10, phase='x_media_initialized')

    def operation(self, opid, operation, gen):
        self.insert('d.pipeline_operation', operation_id=opid, job_id=10, generation=gen, operation=operation, request_sha256='sha')
        self.insert('pipeline_x_operation', operation_id=opid, source_key='x:queue:1', generation=gen, operation=operation, request_sha256='sha')

    def test_fb_acknowledged_no_operation_closes_stale_lease_without_replay(self):
        self.fb()
        preview = reconcile(self.db, 'fb')
        self.assertEqual(len(preview['resolved']), 1)
        self.assertEqual(self.db.execute('SELECT unknown_outcome FROM fb_auto_task').fetchone()[0], 1)
        result = reconcile(self.db, 'fb', apply=True)
        self.assertEqual(len(result['resolved']), 1)
        self.assertEqual(tuple(self.db.execute('SELECT status,unknown_outcome,lease_owner FROM fb_auto_task').fetchone()), ('failed', 0, ''))
        self.assertEqual(self.db.execute('SELECT resource_key FROM d.pipeline_resource').fetchone()[0], 'account:other')
        self.assertEqual(reconcile(self.db, 'fb', apply=True)['resolved'], [])

    def test_fb_intent_never_clears_on_credential_error_or_elapsed_time(self):
        self.fb()
        self.db.execute("UPDATE d.pipeline_job SET external_intent=1,error_code='credential_issue_failed'")
        with self.assertRaises(Review): inspect_fb(self.db, 1)

    def test_x_old_preflight_claim_without_operation_does_not_block(self):
        self.x()
        self.assertEqual(inspect_x(self.db, 1)[-1]['create_post_operations'], 0)
        result = reconcile(self.db, 'x', apply=True)
        self.assertEqual(len(result['resolved']), 1)
        self.assertEqual(tuple(self.db.execute('SELECT unknown_outcome,x_media_id FROM x_post_publish_log').fetchone()), (0, 'media123'))

    def test_x_any_prior_generation_post_intent_prevents_failure(self):
        self.x(); self.operation('old-post', 'x:POST:/2/tweets', 1)
        with self.assertRaises(Review): inspect_x(self.db, 1)

    def test_post_creating_after_media_upload_without_post_request_converges(self):
        self.x()
        self.db.execute("UPDATE x_post_queue SET status='publishing'")
        self.db.execute("UPDATE x_post_publish_log SET status='post_creating'")
        self.insert('pipeline_x_checkpoint', source_key='x:queue:1', phase='x_media_uploaded')
        self.assertEqual(len(reconcile(self.db, 'x', apply=True)['resolved']), 1)
        self.assertEqual(tuple(self.db.execute('SELECT status,unknown_outcome,x_media_id FROM x_post_publish_log').fetchone()), ('failed', 0, 'media123'))

    def test_post_creating_with_request_or_active_execution_stays_unknown(self):
        self.x()
        self.db.execute("UPDATE x_post_queue SET status='publishing'")
        self.db.execute("UPDATE x_post_publish_log SET status='post_creating'")
        self.db.execute("UPDATE d.pipeline_job SET status='running'")
        with self.assertRaises(Review): inspect_x(self.db, 1)
        self.db.execute("UPDATE d.pipeline_job SET status='unknown'")
        self.operation('real-post', 'x:POST:/2/tweets', 2)
        with self.assertRaises(Review): inspect_x(self.db, 1)
        self.assertEqual(self.db.execute('SELECT unknown_outcome FROM x_post_publish_log').fetchone()[0], 1)

    def test_missing_terminal_ack_does_not_expire_to_failure(self):
        self.x(); self.db.execute('DELETE FROM d.pipeline_delivery')
        with self.assertRaises(Review): inspect_x(self.db, 1)

    def test_partial_native_projection_is_repaired_on_next_run(self):
        self.x()
        self.db.execute('UPDATE x_post_publish_log SET unknown_outcome=0')
        self.assertEqual(len(reconcile(self.db, 'x', apply=True)['resolved']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM d.pipeline_job').fetchone()[0], 'failed')

    def test_ack_for_wrong_claim_does_not_close(self):
        self.x(); self.db.execute("UPDATE d.pipeline_delivery SET claim_hash='wrong'")
        with self.assertRaises(Review): inspect_x(self.db, 1)

    def test_late_publication_and_later_checkpoint_win(self):
        self.x(); self.insert('d.pipeline_publication', source_key='x:queue:1')
        with self.assertRaises(Review): inspect_x(self.db, 1)
        self.db.execute('DELETE FROM d.pipeline_publication')
        self.insert('d.pipeline_checkpoint', job_id=10, phase='x_post_created')
        with self.assertRaises(Review): inspect_x(self.db, 1)

    def test_mismatched_native_operation_requires_review(self):
        self.x(); self.db.execute("UPDATE pipeline_x_operation SET request_sha256='different'")
        with self.assertRaises(Review): inspect_x(self.db, 1)

    def test_ready_auto_task_with_unknown_log_converges(self):
        self.x()
        self.insert('a.x_auto_task', id=99, run_id=9, status='ready', execution_queue_id=1, execution_log_id=20, account_id=1,
                    material_id='m', publish_id='', publish_url='', claim_token='', claim_worker='', lease_expires_at_utc='', unknown_outcome=0, finished_at_utc='')
        self.insert('a.x_auto_run', id=9, status='running')
        self.insert('a.x_auto_material_ledger', task_id=99, last_task_status='ready')
        self.assertEqual(len(reconcile(self.db, 'x-tag', apply=True)['resolved']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_task').fetchone()[0], 'failed')
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_run').fetchone()[0], 'failed')

    def test_active_auto_claim_is_preserved(self):
        self.x()
        self.insert('a.x_auto_task', id=99, run_id=9, status='ready', execution_queue_id=1, execution_log_id=20, account_id=1,
                    material_id='m', publish_id='', publish_url='', claim_token='active', claim_worker='worker', lease_expires_at_utc='2099')
        with self.assertRaises(Review): inspect_x(self.db, 1)

    def test_rotation_does_not_starve_newer_unknown(self):
        self.fb()
        first = reconcile(self.db, 'fb', limit=1, cursor=1)
        self.assertEqual(first['cursor'], 1)
