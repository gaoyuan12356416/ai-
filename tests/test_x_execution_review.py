import ast
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from features.x_execution_review import reconcile, refresh_auto_run, TASK_REVIEW, RUN_REVIEW
from features.x_outcome_readback import reconcile as positive_readback
from features.x_auto_posts.run_outcomes import summary, category, read
from features.post_outcome_reconcile import one, rows
from tests import test_x_outcome_readback as fixtures


class ExecutionReviewTests(unittest.TestCase):
    def setUp(self):
        self.save = lambda: fixtures.ReadbackTests.save(self)
        fixtures.ReadbackTests.setUp(self)
        self.db.execute("UPDATE d.pipeline_job SET started_at='2026-12-01T08:30:00Z'")
        self.insert('d.pipeline_event', job_id=10, event_type='claimed', details_json='{"generation":2}', created_at='2026-12-01T08:35:00Z')
        self.insert('d.pipeline_event', job_id=10, event_type='failed', details_json='{"code":"interrupted"}', created_at='2026-12-01T08:36:16Z')
        self.insert('a.x_auto_task', id=99, run_id=9, status='retry_wait', execution_queue_id=1, execution_log_id=None,
                    account_id='1', material_id='m', publish_id='', publish_url='', claim_token='', claim_worker='', lease_expires_at_utc='', unknown_outcome=1, error_code='original')
        self.insert('a.x_auto_run', id=9, status='running')
        self.insert('a.x_auto_material_ledger', task_id=99, last_task_status='retry_wait')

    def test_acknowledged_execution_ends_but_unknown_and_reservations_remain(self):
        preview = reconcile(self.db)
        self.assertEqual(len(preview['ended']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_task').fetchone()[0], 'retry_wait')
        result = reconcile(self.db, apply=True)
        self.assertEqual(result['review'], [])
        self.assertEqual(tuple(self.db.execute('SELECT status,unknown_outcome,error_code,finished_at_utc,next_attempt_at_utc FROM a.x_auto_task').fetchone()), ('failed', 1, TASK_REVIEW, '2026-12-01T08:36:16Z', ''))
        self.assertEqual(tuple(self.db.execute('SELECT status,unknown_outcome,x_post_id FROM x_post_publish_log').fetchone()), ('post_creating', 1, ''))
        self.assertEqual(tuple(self.db.execute('SELECT status,finished_at FROM d.pipeline_job').fetchone()), ('unknown', '2026-12-01T08:36:16Z'))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM d.pipeline_resource').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM a.x_auto_material_ledger').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT error_code FROM a.x_auto_run').fetchone()[0], RUN_REVIEW)
        self.assertEqual(reconcile(self.db, apply=True)['ended'], [])

    def test_age_without_original_end_receipt_cannot_end(self):
        self.db.execute('DELETE FROM d.pipeline_delivery')
        self.assertEqual(reconcile(self.db, apply=True)['ended'], [])
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_task').fetchone()[0], 'retry_wait')

    def test_active_worker_or_auto_claim_is_not_terminated(self):
        self.db.execute("UPDATE d.pipeline_job SET status='running'")
        self.assertEqual(reconcile(self.db, apply=True)['ended'], [])
        self.db.execute("UPDATE d.pipeline_job SET status='unknown'")
        self.db.execute("UPDATE a.x_auto_task SET claim_token='active',claim_worker='worker',lease_expires_at_utc='2099'")
        self.assertEqual(reconcile(self.db, apply=True)['ended'], [])

    def test_old_failed_unknown_without_review_proof_keeps_execution_open(self):
        self.db.execute("UPDATE a.x_auto_task SET status='failed'")
        refresh_auto_run(self.db, 9, '2026-12-08T10:00:00Z')
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_run').fetchone()[0], 'running')

    def test_late_positive_get_can_settle_closed_review(self):
        reconcile(self.db, apply=True)
        result = positive_readback(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(result['review'], [])
        self.assertEqual(len(result['confirmed']), 1)
        self.assertEqual(tuple(self.db.execute('SELECT status,unknown_outcome,publish_id FROM a.x_auto_task').fetchone()), ('published', 0, '9999'))
        self.assertEqual(tuple(self.db.execute('SELECT status,error_code,error_message FROM a.x_auto_run').fetchone()), ('completed', '', ''))

    def test_79_accounts_are_disjoint_and_only_execution_is_finished(self):
        tasks = []
        for status, count in [('published', 38), ('no_candidate', 7), ('skipped', 16), ('failed', 17)]:
            tasks.extend(dict(id=len(tasks)+i+1, status=status, unknown_outcome=0) for i in range(count))
        tasks.append(dict(id=79, status='failed', unknown_outcome=1, error_code=TASK_REVIEW, finished_at_utc='2026-12-01T08:36:16Z'))
        result = summary(SimpleNamespace(status='partial_failed'), tasks, {}, '2026-12-08T10:00:00Z')
        self.assertEqual(result['display_status'], 'completed_needs_review')
        self.assertEqual(result['task_count'], 79)
        self.assertEqual(result['unfinished_task_count'], 0)
        self.assertEqual(result['execution_finished_task_count'], 79)
        self.assertEqual(result['review_task_count'], 1)
        self.assertEqual(result['outcome_unknown_task_count'], 1)
        self.assertEqual(result['published_task_count'], 38)
        self.assertEqual(result['failed_task_count'], 17)
        self.assertEqual(sum(result['task_counts'].values()), 79)

    def test_active_unknown_not_relabelled_and_other_work_continues(self):
        pending = dict(id=1, status='retry_wait', unknown_outcome=1, error_code='x_auto_publish_outcome_unknown')
        ended = dict(id=2, status='failed', unknown_outcome=1, error_code=TASK_REVIEW, finished_at_utc='2026-12-01T08:36:16Z')
        live = dict(id=3, status='publishing', unknown_outcome=0)
        result = summary(SimpleNamespace(status='running'), [pending, ended, live], {}, '2026-12-08T10:00:00Z')
        self.assertEqual(category(pending, {}, ''), 'unknown')
        self.assertEqual(result['display_status'], 'running')
        self.assertEqual(result['unfinished_task_count'], 2)
        self.assertEqual(result['review_task_count'], 1)
        self.assertEqual(result['task_counts']['active'], 1)

    def test_list_projection_reads_the_same_review_reason_as_detail(self):
        reconcile(self.db, apply=True)
        columns = {r[1] for r in self.db.execute('PRAGMA a.table_info(x_auto_task)')}
        for field in ('scheduled_at_utc', 'selected_at_utc', 'reserved_at_utc', 'bridged_at_utc'):
            if field not in columns:
                self.db.execute('ALTER TABLE a.x_auto_task ADD COLUMN '+field+' TEXT')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'auto.sqlite3'
            with closing(sqlite3.connect(path)) as output:
                self.db.backup(output, name='a')
            result, _ = read(SimpleNamespace(db_path=path), [SimpleNamespace(id=9, status='failed')], '2026-12-08T10:00:00Z')
        self.assertEqual(result[9]['display_status'], 'completed_needs_review')
        self.assertEqual(result[9]['unfinished_task_count'], 0)
        self.assertEqual(result[9]['review_task_count'], 1)

    def test_receipt_settlement_cannot_reopen_review_and_clears_late_success(self):
        # Exercise the actual SQL projection without loading unrelated live
        # publisher dependencies absent from this standalone reconciler checkout.
        path = Path(__file__).resolve().parents[1] / 'features/x_tag_publish/receipt_settlement.py'
        function = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
                        if isinstance(n, ast.FunctionDef) and n.name == 'refresh_run')
        scope = dict(one=one, rows=rows, TERMINAL={'published', 'failed', 'skipped', 'no_candidate', 'canceled'})
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), scope)
        refresh = scope['refresh_run']
        self.db.execute('CREATE TABLE a.x_auto_event(run_id,event_type,from_status,to_status,message,details_json,created_at)')
        reconcile(self.db, apply=True)
        refresh(self.db, 9, '2026-12-08T10:00:00Z')
        self.assertEqual(tuple(self.db.execute('SELECT status,error_code FROM a.x_auto_run').fetchone()), ('failed', RUN_REVIEW))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM a.x_auto_event').fetchone()[0], 0)
        self.db.execute("UPDATE a.x_auto_task SET status='published',unknown_outcome=0,error_code=''")
        refresh(self.db, 9, '2026-12-08T10:00:01Z')
        self.assertEqual(tuple(self.db.execute('SELECT status,error_code,error_message FROM a.x_auto_run').fetchone()), ('completed', '', ''))
