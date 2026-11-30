import concurrent.futures
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from features.x_tag_publish.submissions import Error, Submissions


class SubmissionTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'queue.sqlite3'
        self.actor = dict(tenant_key='tenant', user_id='operator', name='Test')
        self.request = dict(expected_version=3, confirmed=True, idempotency_key='same-operation',
                            candidate_pool=dict(kind='drama', id_type='resource_id', ids=['XEY472','XS196']))
        self.jobs = Submissions(self.path)
        self.jobs.initialize()

    def test_submit_while_owner_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        def owner(template_id, body):
            self.assertEqual((template_id, body['_actor']), (7, self.actor))
            self.assertEqual(body['idempotency_key'], self.request['idempotency_key'])
            entered.set()
            self.assertTrue(release.wait(5))
            return dict(ok=True, run_id=741)
        self.jobs.submit = owner
        first = self.jobs.accept(7, self.request, self.actor)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            working = executor.submit(self.jobs.process_one)
            try:
                self.assertTrue(entered.wait(2))
                futures = [executor.submit(self.jobs.accept, 7, self.request, self.actor) for _ in range(3)]
                for item in futures:
                    self.assertEqual(item.result(timeout=2)['submission_id'], first['submission_id'])
                self.assertEqual(self.jobs.recent(self.actor)['items'][0]['state'], 'processing')
            finally:
                release.set()
            self.assertTrue(working.result())
        self.assertFalse(self.jobs.process_one())
        self.assertEqual(self.jobs.recent(self.actor)['items'][0]['run_id'], 741)

    def test_recovery_after_lost_reply_and_restart(self):
        calls = []
        def owner(template_id, payload):
            calls.append(payload['idempotency_key'])
            if len(calls) == 1:
                raise Error('service_unavailable', 'timeout', 503)
            return dict(ok=True, run_id=123)
        self.jobs.submit = owner
        self.jobs.accept(7, self.request, self.actor)
        self.jobs.process_one()
        self.assertEqual(self.jobs.recent(self.actor)['items'][0]['state'], 'retry')
        with closing(self.jobs.connect()) as db, db:
            db.execute("UPDATE submission SET state='processing',due=0")
        resumed = Submissions(self.path, owner)
        resumed.initialize()
        resumed.process_one()
        self.assertEqual(calls, [self.request['idempotency_key']] * 2)
        self.assertEqual(resumed.recent(self.actor)['items'][0]['run_id'], 123)

    def test_rejection_and_owner_isolation(self):
        with self.assertRaises(Error):
            self.jobs.accept(7, dict(self.request, confirmed=False), self.actor)
        job = self.jobs.accept(7, self.request, self.actor)
        other = dict(self.actor, tenant_key='second')
        with self.assertRaises(Error):
            self.jobs.accept(7, self.request, other)
        with self.assertRaises(Error):
            self.jobs.accept(7, dict(self.request, expected_version=4), self.actor)
        with self.assertRaises(Error):
            self.jobs.recent(other, job['submission_id'])
        self.assertEqual(self.jobs.recent(other)['items'], [])
        def reject(template_id, payload):
            raise Error('candidate_pool_invalid', '没有可用候选', 409)
        self.jobs.submit = reject
        self.jobs.process_one()
        row = self.jobs.recent(self.actor, job['submission_id'])['items'][0]
        self.assertEqual((row['state'], row['message'], row['run_id']), ('rejected','没有可用候选',None))
        self.assertFalse(self.jobs.process_one())
