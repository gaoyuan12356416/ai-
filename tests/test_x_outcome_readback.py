import copy
import json
from pathlib import Path
import tempfile
import unittest

from features.x_outcome_readback import snapshot, inspect, timeline_readback, reconcile
from features.post_outcome_reconcile import Review
from tests import test_post_outcome_reconcile as fixtures


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        fixtures.OutcomeTests.setUp(self)
        self.insert = lambda *a, **k: fixtures.OutcomeTests.insert(self, *a, **k)
        self.job = lambda *a, **k: fixtures.OutcomeTests.job(self, *a, **k)
        self.operation = lambda *a, **k: fixtures.OutcomeTests.operation(self, *a, **k)
        fixtures.OutcomeTests.x(self)
        for table, columns in {
            'x_post_queue': ["source_type TEXT DEFAULT 'material'", "pool_item_id INTEGER", "material_key TEXT DEFAULT 'm'"],
            'x_post_publish_log': ["short_url TEXT DEFAULT 'https://example.test/s/1'", "post_text TEXT DEFAULT 'frozen text'", "started_at TEXT DEFAULT '2026-12-01T08:30:00Z'"],
            'pipeline_x_operation': ["created_at TEXT DEFAULT '2026-12-01T08:36:15Z'"],
            'd.pipeline_job': ["owner_user_id TEXT DEFAULT 'owner'", "owner_tenant_key TEXT DEFAULT 'tenant'", "required_module TEXT DEFAULT 'x'"],
            'a.x_auto_task': ["published_at_utc TEXT"],
        }.items():
            for column in columns:
                self.db.execute('ALTER TABLE ' + table + ' ADD COLUMN ' + column)
        self.db.executescript('''
            DROP TABLE d.pipeline_publication;
            CREATE TABLE d.pipeline_publication(source_key PRIMARY KEY,job_id,channel,owner_user_id,owner_tenant_key,required_module,node_id,publish_id,published_at,proof_json);
            CREATE TABLE x_authorized_account(id PRIMARY KEY,x_user_id);
            INSERT INTO x_authorized_account VALUES(1,'1234');
            CREATE TABLE x_post_material_pool(id PRIMARY KEY,material_key,status,published_at,last_checked_at,last_error_code,last_error_message,updated_at);
        ''')
        self.operation('real-post', 'x:POST:/2/tweets', 2)
        self.db.execute("UPDATE x_post_queue SET status='publishing'")
        self.db.execute("UPDATE x_post_publish_log SET status='post_creating'")
        self.q, self.log, self.ops, self.fingerprint = snapshot(self.db, 1)
        self.post = dict(id='9999', author_id='1234', created_at='2026-12-01T08:36:15.000Z',
                         attachments={'media_keys': ['7_media123']},
                         entities={'urls': [{'expanded_url': self.log['short_url']}]})
        self.evidence = dict(lane='x', queue_id=1, result='confirmed', fingerprint=self.fingerprint,
                             checked_at='2026-12-08T09:00:00Z', x_user_id='1234', post=self.post)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'x-1.json'
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.evidence))

    def test_exact_post_confirms_with_original_time_and_is_idempotent(self):
        preview = reconcile(self.db, 'x', self.directory.name)
        self.assertEqual(len(preview['confirmed']), 1)
        self.assertEqual(self.db.execute('SELECT unknown_outcome FROM x_post_publish_log').fetchone()[0], 1)
        applied = reconcile(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(applied['review'], [])
        self.assertEqual(tuple(self.db.execute('SELECT status,unknown_outcome,x_post_id,published_at FROM x_post_publish_log').fetchone()), ('published', 0, '9999', '2026-12-01T08:36:15Z'))
        self.assertEqual(self.db.execute('SELECT status FROM d.pipeline_job').fetchone()[0], 'completed')
        self.assertEqual(self.db.execute('SELECT resource_key FROM d.pipeline_resource').fetchone()[0], 'account:other')
        self.assertEqual(reconcile(self.db, 'x', self.directory.name, apply=True)['confirmed'], [])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM d.pipeline_event').fetchone()[0], 1)

    def test_empty_timeline_and_http_failure_never_change_outcome(self):
        result = timeline_readback(self.log, self.ops, {'x_user_id': '1234'}, lambda *a: {'meta': {'result_count': 0}})
        self.assertEqual(result['reason'], 'not_found_is_not_failure')
        self.evidence.update(result)
        with self.assertRaises(Review):
            inspect(self.db, self.evidence)
        self.assertEqual(self.db.execute('SELECT unknown_outcome FROM x_post_publish_log').fetchone()[0], 1)

    def test_canonical_source_sync_to_published_remains_settled(self):
        reconcile(self.db, 'x', self.directory.name, apply=True)
        self.db.execute("UPDATE d.pipeline_job SET status='published'")
        result = reconcile(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(result, {'confirmed': [], 'review': []})
        self.assertEqual(self.db.execute('SELECT status FROM d.pipeline_job').fetchone()[0], 'published')

    def mobo(self):
        from features.x_tag_verified_failure import request_digest
        link = 'https://ai.yingliangads.com/m/abcDEF0000000123'
        self.db.execute('UPDATE x_post_publish_log SET post_text=?', ('The story & more ' + link,))
        log = snapshot(self.db, 1)[1]
        for table in ('pipeline_x_operation', 'd.pipeline_operation'):
            self.db.execute("UPDATE " + table + " SET request_sha256=? WHERE operation_id='real-post'",
                            (request_digest(log),))
        self.q, self.log, self.ops, self.fingerprint = snapshot(self.db, 1)
        self.post.update(text='The story &amp; more https://t.co/link https://t.co/media',
                         entities={'urls': [{'url': 'https://t.co/link', 'expanded_url': link},
                                            {'url': 'https://t.co/media', 'expanded_url': 'https://x.com/user/status/9999/video/1'}]})
        result = timeline_readback(self.log, self.ops, {'x_user_id': '1234'},
                                   lambda *a: {'data': [self.post], 'meta': {}})
        self.evidence.update(result, fingerprint=self.fingerprint)
        self.save()
        return link

    def test_mobo_matches_the_frozen_post_instead_of_the_background_link(self):
        link = self.mobo()
        self.assertEqual(self.evidence['result'], 'confirmed')
        result = reconcile(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(result['review'], [])
        self.assertEqual(result['confirmed'][0]['matched_url'], link)
        self.assertEqual(tuple(self.db.execute('SELECT x_post_id,short_url,attempt_count FROM x_post_publish_log').fetchone()),
                         ('9999', self.log['short_url'], 1))
        self.assertFalse(reconcile(self.db, 'x', self.directory.name, apply=True)['confirmed'])

    def test_mobo_rejects_changed_text_url_media_permalink_or_signature(self):
        self.mobo()
        for key in ('text', 'url', 'media_url', 'request'):
            post, ops = copy.deepcopy(self.post), copy.deepcopy(self.ops)
            if key == 'text':
                post['text'] = 'Different ' + post['text']
            elif key == 'url':
                post['entities']['urls'][0]['expanded_url'] += 'X'
            elif key == 'media_url':
                post['entities']['urls'][1]['expanded_url'] = 'https://x.com/user/status/8888/video/1'
            else:
                next(r for r in ops if r['operation'] == 'x:POST:/2/tweets')['request_sha256'] = 'other'
            result = timeline_readback(self.log, ops, {'x_user_id': '1234'}, lambda *a: {'data': [post]})
            self.assertEqual(result['result'], 'review', key)
        with self.assertRaises(Review):
            inspect(self.db, dict(self.evidence, complete=False))
        self.insert('d.pipeline_publication', source_key='another', channel='x', publish_id='9999')
        with self.assertRaises(Review):
            inspect(self.db, self.evidence)

    def test_wrong_author_media_shortlink_or_time_cannot_confirm(self):
        changes = [dict(author_id='different'), dict(attachments={'media_keys': ['7_other']}),
                   dict(entities={'urls': [{'expanded_url': 'https://example.test/s/2'}]}),
                   dict(created_at='2026-12-02T08:36:15Z')]
        for change in changes:
            evidence = copy.deepcopy(self.evidence)
            evidence['post'].update(change)
            with self.subTest(change=change), self.assertRaises(Review):
                inspect(self.db, evidence)

    def test_incomplete_or_duplicate_timeline_stays_review(self):
        other = dict(self.post, id='8888')
        both = timeline_readback(self.log, self.ops, {'x_user_id': '1234'}, lambda *a: {'data': [self.post, other], 'meta': {}})
        self.assertEqual(both['reason'], 'multiple_matching_posts')
        partial = timeline_readback(self.log, self.ops, {'x_user_id': '1234'}, lambda *a: {'data': [self.post], 'meta': {'next_token': 'next'}})
        self.assertEqual(partial['result'], 'review')
        self.assertEqual(partial['pages'], 5)

    def test_native_fingerprint_or_account_change_rejects_old_evidence(self):
        self.db.execute("UPDATE x_post_publish_log SET short_url='changed'")
        with self.assertRaises(Review): inspect(self.db, self.evidence)
        self.db.execute('UPDATE x_post_publish_log SET short_url=?', (self.log['short_url'],))
        self.db.execute("UPDATE x_authorized_account SET x_user_id='5678'")
        with self.assertRaises(Review): inspect(self.db, self.evidence)

    def test_active_job_and_conflicting_publication_are_not_overwritten(self):
        self.db.execute("UPDATE d.pipeline_job SET status='running'")
        with self.assertRaises(Review): inspect(self.db, self.evidence)
        self.db.execute("UPDATE d.pipeline_job SET status='unknown'")
        self.insert('d.pipeline_publication', source_key='x:queue:1', publish_id='other')
        with self.assertRaises(Review): inspect(self.db, self.evidence)

    def test_auto_projection_preserves_original_publish_date_and_recovers_partial_commit(self):
        self.insert('a.x_auto_task', id=99, run_id=9, status='retry_wait', execution_queue_id=1, execution_log_id=None,
                    account_id='1', material_id='m', publish_id='', publish_url='', claim_token='', claim_worker='', lease_expires_at_utc='', unknown_outcome=1)
        self.insert('a.x_auto_run', id=9, status='running')
        self.insert('a.x_auto_material_ledger', task_id=99, last_task_status='retry_wait')
        result = reconcile(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(result['review'], [])
        self.assertEqual(tuple(self.db.execute('SELECT status,published_at_utc,unknown_outcome FROM a.x_auto_task').fetchone()), ('published', '2026-12-01T08:36:15Z', 0))
        self.db.execute("UPDATE a.x_auto_task SET status='retry_wait',unknown_outcome=1")
        self.db.execute("UPDATE d.pipeline_job SET status='unknown'")
        result = reconcile(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(len(result['confirmed']), 1)
        self.assertEqual(self.db.execute('SELECT status FROM a.x_auto_run').fetchone()[0], 'completed')

    def test_active_auto_claim_and_repost_are_not_resolved_as_direct(self):
        self.insert('a.x_auto_task', id=99, run_id=9, status='retry_wait', execution_queue_id=1, execution_log_id=None,
                    account_id=1, material_id='m', publish_id='', publish_url='', claim_token='active', claim_worker='worker', lease_expires_at_utc='2099', unknown_outcome=1)
        with self.assertRaises(Review): inspect(self.db, self.evidence)
        self.db.execute('DELETE FROM a.x_auto_task')
        self.insert('x_post_repost_ledger', queue_id=1)
        with self.assertRaises(Review): inspect(self.db, self.evidence)

    def test_material_pool_preserves_published_fact(self):
        self.db.execute('UPDATE x_post_queue SET pool_item_id=7')
        self.insert('x_post_material_pool', id=7, material_key='m', status='unpublished')
        self.evidence['fingerprint'] = snapshot(self.db, 1)[-1]
        self.save()
        result = reconcile(self.db, 'x', self.directory.name, apply=True)
        self.assertEqual(result['review'], [])
        self.assertEqual(tuple(self.db.execute('SELECT status,published_at FROM x_post_material_pool').fetchone()), ('published', '2026-12-01T08:36:15Z'))
