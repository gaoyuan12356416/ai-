"""Original permit, delivery and HTTP result fixtures. No live transports."""
import json
from pathlib import Path
import unittest

from features.post_outcome_reconcile import reconcile
from features.x_tag_verified_failure import request_digest
from tests import test_x_execution_review as fixtures


class TagFailureTests(unittest.TestCase):
    def setUp(self):
        fixtures.ExecutionReviewTests.setUp(self)
        self.db.executescript("""
            ALTER TABLE d.pipeline_operation ADD COLUMN created_at TEXT DEFAULT '2026-12-01T08:36:10Z';
            CREATE TABLE x_tag_failed_delivery(receipt_id,job_id,source_key,generation,node_id,error_code);
            INSERT INTO x_tag_failed_delivery VALUES('failure',10,'x:queue:1',2,'node','x_upstream_error');
            CREATE TABLE x_readback_settled(queue_id);
            CREATE TABLE x_post_manual_preflight_failure(manual_run_id);
            CREATE TABLE x_post_manual_run(id,trigger_source,external_task_key,expected_count,status,
              queued_count,published_count,failed_count,unknown_count,finished_at,updated_at);
            INSERT INTO x_post_manual_run VALUES(55,'auto_template','x-auto-task-99',1,'needs_review',1,0,0,1,'','');
            CREATE TABLE a.x_auto_event(run_id,task_id,event_type,from_status,to_status,message,details_json,created_at);
            ALTER TABLE a.x_auto_task ADD COLUMN template_id INTEGER DEFAULT 7;
            ALTER TABLE a.x_auto_material_ledger ADD COLUMN template_id INTEGER DEFAULT 7;
            ALTER TABLE a.x_auto_material_ledger ADD COLUMN canonical_queue_id INTEGER DEFAULT 1;
            ALTER TABLE a.x_auto_material_ledger ADD COLUMN confirmed_at_utc TEXT DEFAULT '2026-12-01T08:00:00Z';
            ALTER TABLE a.x_auto_material_ledger ADD COLUMN material_id TEXT DEFAULT 'm';
            ALTER TABLE a.x_auto_material_ledger ADD COLUMN run_id INTEGER DEFAULT 9;
            UPDATE x_post_queue SET manual_run_id=55;
            UPDATE a.x_auto_task SET execution_run_id=55;
            INSERT INTO pipeline_x_checkpoint VALUES('x:queue:1','x_media_uploaded');
            INSERT INTO d.pipeline_checkpoint VALUES(10,'x_media_uploaded');
            INSERT INTO d.pipeline_resource VALUES('task:x:queue:1',10,2,1,0);
            UPDATE d.pipeline_job SET error_code='x_upstream_error',error_message='X Post创建失败(HTTP 400): invalid';
        """)
        self.db.execute("UPDATE d.pipeline_event SET details_json=? WHERE event_type='failed'",
                        (json.dumps(dict(code='x_upstream_error', unknown=True)),))
        for table in ('pipeline_x_operation', 'd.pipeline_operation'):
            self.db.execute("UPDATE " + table + " SET request_sha256=? WHERE operation_id='real-post'",
                            (request_digest(self.log),))

    def check(self, apply=True):
        return reconcile(self.db, 'x-tag', apply=apply, tag_readback_dir=self.directory.name)

    def row(self, sql):
        return tuple(self.db.execute(sql).fetchone())

    def deny(self, code='x_auto_hit_origin_invalid'):
        self.db.execute("UPDATE d.pipeline_job SET error_code=?,error_message=''", (code,))
        self.db.execute("UPDATE x_tag_failed_delivery SET error_code=?", (code,))
        self.db.execute("DELETE FROM pipeline_x_operation WHERE operation_id='real-post'")
        self.db.execute("UPDATE d.pipeline_event SET details_json=? WHERE event_type='failed'",
                        (json.dumps(dict(code=code, unknown=True)),))
        self.insert('d.pipeline_event', job_id=10, event_type='failed',
                    details_json=json.dumps(dict(code=code, unknown=True)), created_at='2026-12-01T08:36:18Z')

    def test_rejection_preserves_queue_attempt_and_binding_and_converges_only_once(self):
        self.assertEqual(self.check(False)['resolved'][0]['http_status'], 400)
        self.assertEqual(self.row('SELECT status FROM x_post_queue'), ('publishing',))
        self.assertEqual(self.check()['review'], [])
        self.assertEqual(self.row('SELECT status,unknown_outcome,attempt_count,x_post_id FROM x_post_publish_log'),
                         ('failed',0,1,''))
        self.assertEqual(self.row('SELECT status,unknown_outcome,execution_queue_id,finished_at_utc FROM a.x_auto_task'),
                         ('failed',0,1,'2026-12-01T08:36:16Z'))
        self.assertEqual(self.row('SELECT status,finished_at_utc FROM a.x_auto_run'), ('failed','2026-12-01T08:36:16+00:00'))
        self.assertEqual(self.row('SELECT canonical_queue_id,material_id FROM a.x_auto_material_ledger'), (1,'m'))
        self.assertEqual(self.row('SELECT failed_count,unknown_count FROM x_post_manual_run'), (1,0))
        self.assertEqual(self.row('SELECT count(*) FROM d.pipeline_resource'), (2,))
        self.assertEqual(self.row('SELECT count(*) FROM pipeline_x_operation'), (2,))
        self.assertEqual(self.check()['resolved'], [])
        self.assertEqual(self.row('SELECT count(*) FROM a.x_auto_event'), (1,))

    def test_permit_denied_only_with_original_stop_and_no_native_post(self):
        self.deny()
        self.assertEqual(self.check()['resolved'][0]['conclusion'], 'x_post_permit_denied')
        self.assertEqual(self.row("SELECT status,next_attempt_at_utc FROM a.x_auto_task"), ('failed',''))

    def test_account_failure_requires_the_issue_failure_in_addition_to_the_stop(self):
        self.deny('x_accounts_unavailable')
        self.assertEqual(len(self.check(False)['resolved']), 1)
        self.db.execute("DELETE FROM d.pipeline_event WHERE created_at='2026-12-01T08:36:16Z'")
        self.assertEqual(self.check()['resolved'], [])

    def test_refused_http_codes_are_exact_and_never_inferred_from_error_text(self):
        for code in (400,402,403,429,500,503):
            self.db.execute('UPDATE d.pipeline_job SET error_message=?', ('X Post创建失败(HTTP %d): HTTP 400' % code,))
            self.assertEqual(bool(self.check(False)['resolved']), code in (400,402,403))
        self.assertEqual(self.check()['resolved'], [])
        self.assertEqual(self.row('SELECT unknown_outcome FROM x_post_publish_log'), (1,))
        self.assertEqual(self.row('SELECT count(*) FROM d.pipeline_resource'), (3,))

    def test_positive_file_active_claim_or_conflicting_receipt_prevents_projection(self):
        path = Path(self.directory.name) / 'x-tag-1.json'
        path.write_text('{}')
        self.assertEqual(self.check()['resolved'], [])
        path.unlink()
        for sql in [
            "UPDATE a.x_auto_task SET claim_worker='worker'",
            "UPDATE d.pipeline_job SET status='running'",
            "UPDATE x_tag_failed_delivery SET receipt_id='wrong'",
            "UPDATE x_post_publish_log SET x_post_id='published'",
            "UPDATE x_post_publish_log SET post_text='changed'",
            "UPDATE a.x_auto_material_ledger SET canonical_queue_id=2",
            "UPDATE x_tag_failed_delivery SET generation=1",
            "INSERT INTO d.pipeline_receipt VALUES(10)",
            "INSERT INTO d.pipeline_checkpoint VALUES(10,'x_source_published')",
            "DELETE FROM pipeline_x_operation WHERE operation_id='real-post'",
            "INSERT INTO d.pipeline_operation SELECT 'another',job_id,generation,operation,request_sha256,created_at FROM d.pipeline_operation WHERE operation_id='real-post'",
        ]:
            with self.subTest(sql=sql):
                self.db.execute(sql)
                self.assertEqual(self.check()['resolved'], [])
                self.assertEqual(self.row('SELECT count(*) FROM a.x_auto_event'), (0,))
                self.assertEqual(self.row('SELECT unknown_outcome FROM x_post_publish_log'), (1,))
                self.assertEqual(self.row('SELECT count(*) FROM d.pipeline_resource'), (3,))
                self.doCleanups()
                self.setUp()

    def test_active_sibling_keeps_run_running(self):
        self.insert('a.x_auto_task', id=100, run_id=9, status='preparing', unknown_outcome=0)
        self.assertEqual(len(self.check()['resolved']), 1)
        self.assertEqual(self.row("SELECT status,finished_at_utc FROM a.x_auto_run"), ('running',''))

    def test_late_failure_keeps_unresolved_sibling_in_review(self):
        self.insert('a.x_auto_task', id=100, run_id=9, status='failed', unknown_outcome=1,
                    error_code='x_auto_execution_ended_unknown', finished_at_utc='2026-12-01T08:39:00Z')
        self.assertEqual(len(self.check()['resolved']), 1)
        self.assertEqual(self.row("SELECT error_code FROM a.x_auto_run"), ('x_auto_run_outcome_review',))
