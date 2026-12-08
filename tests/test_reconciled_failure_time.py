import json
import sqlite3
import unittest
from features.reconciled_failure_time import correct_settled


class FailureTimeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE pipeline_job(id INTEGER PRIMARY KEY,source_key,generation,channel,stage,status,
                started_at,finished_at,error_code,canonical_receipt,external_intent,hold_reason);
            CREATE TABLE pipeline_event(id INTEGER PRIMARY KEY,job_id,event_type,details_json,created_at);
        ''')
        proof = json.dumps(dict(conclusion='media_failed_before_post',job_id=1,source_key='x:queue:1',
                                generation=1,create_post_operations=0))
        self.db.execute('INSERT INTO pipeline_job VALUES(1,?,1,?,?,?,?,?,?,?,?,?)',
            ('x:queue:1','x','publish','failed','2026-11-03T01:00:00+00:00','2026-12-08T04:00:00+00:00',
             'interrupted',proof,1,'preserved'))
        self.db.execute('INSERT INTO pipeline_event VALUES(1,1,?,?,?)',
            ('failed','{"code":"interrupted","unknown":true}','2026-11-03T01:20:00+00:00'))

    def test_preview_apply_and_idempotence_preserve_execution_facts(self):
        before = dict(self.db.execute('SELECT * FROM pipeline_job').fetchone())
        self.assertEqual(len(correct_settled(self.db)['corrected']), 1)
        self.assertEqual(dict(self.db.execute('SELECT * FROM pipeline_job').fetchone()), before)
        self.assertEqual(len(correct_settled(self.db, apply=True)['corrected']), 1)
        after = dict(self.db.execute('SELECT * FROM pipeline_job').fetchone())
        before['finished_at'] = '2026-11-03T01:20:00+00:00'
        self.assertEqual(after, before)
        self.assertEqual(correct_settled(self.db, apply=True)['corrected'], [])
        self.assertEqual(self.db.execute('SELECT count(*) FROM pipeline_event').fetchone()[0], 2)

    def test_new_generation_does_not_borrow_old_failure(self):
        self.db.execute("UPDATE pipeline_job SET started_at='2026-12-08T01:00:00+00:00'")
        result = correct_settled(self.db, apply=True)
        self.assertEqual(result['corrected'], [])
        self.assertEqual(result['missing_evidence'], [1])

    def test_claim_boundary_protects_a_preserved_old_started_at(self):
        self.db.execute('INSERT INTO pipeline_event VALUES(2,1,?,?,?)',
            ('claimed','{"generation":1}','2026-12-08T01:00:00+00:00'))
        self.assertEqual(correct_settled(self.db, apply=True)['corrected'], [])

    def test_unknown_and_published_outcomes_are_untouched(self):
        for status in ('unknown', 'published', 'running'):
            self.db.execute('UPDATE pipeline_job SET status=?',(status,))
            self.assertEqual(correct_settled(self.db, apply=True)['corrected'], [])

    def test_conflicting_proof_is_untouched(self):
        self.db.execute("UPDATE pipeline_job SET canonical_receipt=?",(json.dumps(dict(
            conclusion='media_failed_before_post',job_id=1,source_key='x:queue:1',generation=2,create_post_operations=0)),))
        self.assertEqual(correct_settled(self.db, apply=True)['corrected'], [])

    def test_different_error_event_is_not_a_failure_time(self):
        self.db.execute("UPDATE pipeline_event SET details_json='{}'")
        self.assertEqual(correct_settled(self.db, apply=True)['corrected'], [])
