from unittest import TestCase
from unittest.mock import patch
import test_grant_writers as old
import trial_20261231 as trial
import grant_913 as g
import schedule_913 as q
import grant_writers as w

class Single(TestCase):
    post=old.Writers.post

    def setUp(self):
        old.Writers.setUp(self)
        self.queue.update(phase='cooldown',blocked_at=self.now-10,reason='graph_403_4_0',next=self.now+q.COLD,
                          writer_cursor=6,operator_errors={})
        g.atomic(q.MARKER,dict(at=self.now-10,reason=self.queue['reason'],after=q.COLD))
        (g.ROOT/'backup').mkdir()
        q.save(self.queue)
        self.gs.active_writer='954'
        self.gs.readers=(w.RECORD['954'],w.RECORD['97'])

    def run_trial(self):
        with patch.multiple(trial,PAGE='1000',BLOCK=self.now-10,BASE=g.ROOT):
            trial.guard(self.queue)
            trial.submit(self.queue,self.gs,set(),self.db)

    def test_single_success_does_not_release_or_replay(self):
        self.run_trial()
        self.assertEqual(self.writes,[('954','1','1000')])
        self.assertTrue(q.verified(q.previous('1000')))
        self.assertFalse(q.previous('1000')['recovery_probe'])
        self.assertEqual(g.read(q.STATE)['phase'],'cooldown')
        self.assertEqual(g.read(q.STATE)['next'],self.now+q.COLD)
        self.assertTrue(q.MARKER.exists())
        with self.assertRaises(g.Failure):self.run_trial()
        self.assertEqual(len(self.writes),1)

    def test_uncertain_stays_pending_and_bound(self):
        self.failures['954']='transport_ReadTimeout'
        self.run_trial()
        self.assertEqual(self.queue['jobs']['1000']['status'],'pending')
        with self.assertRaises(g.Failure):self.run_trial()
        self.assertEqual(len(self.writes),1)

    def test_changed_scope_no_writes(self):
        self.db.execute.return_value.fetchone.return_value=('ok','{"scope":"ai"}')
        with self.assertRaises(g.Failure):self.run_trial()
        self.assertFalse(self.writes)

    def test_rate_limit_is_not_retried(self):
        self.failures['954']='graph_403_4_0'
        self.run_trial()
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.queue['phase'],'cooldown')
        self.assertEqual(self.queue['jobs']['1000']['status'],'ready')
