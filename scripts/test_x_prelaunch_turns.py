"""Scoped contention and eligibility tests for X Tag first selections."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.x_auto_posts import prelaunch_turns as turns
from features.x_auto_posts.publisher import AutoLiveGates
from scripts import test_x_auto_post_service as fixtures
from scripts.test_x_auto_post_validation import valid_payload


class Languages(unittest.TestCase):
    def test_recent_supply_does_not_starve_small_languages(self):
        snapshot = dict(en=20, ja=22, es=22, ko=20, de=22)
        choices = [('en',336,289,1),('ja',358,160,2),('es',86,55,3),
                   ('ko',67,29,4),('de',73,34,5)]
        recent = ['en'] * 20
        for _ in range(60):
            recent.append(turns.next_language(choices,snapshot,recent[-20:]))
        self.assertNotEqual(recent[20],'en')
        self.assertEqual(set(recent[20:28]),set(snapshot)-{'en'})
        self.assertEqual(set(recent[-20:]),set(snapshot))

    def test_missing_inventory_and_inactive_language(self):
        choices=[('en',10,1,2),('de',10,1,1)]
        self.assertEqual(turns.next_language(choices, {}, ['en','ja']), 'de')


class Turns(unittest.TestCase):
    def setUp(self):
        f = fixtures.XAutoPostServiceTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.addCleanup(f.tearDown)
        self.store = f.store
        with f.store._transaction() as c:
            c.execute("UPDATE social_random_policy SET effective_date='2026-08-12'")
        service = f.service(AutoLiveGates(True, True, True))
        template = service.create_template(f.actor(valid_payload(schedule={"mode": "random", "daily_count": 2})))['template']
        service.set_enabled(template["id"], True, f.actor({"expected_version": 1}))
        self.now = f.clock.value = datetime(2026,8,11,16,0,tzinfo=timezone.utc)
        service.tick()
        self.patcher = patch.object(turns, 'NEW', template['id'])
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.ids = sorted(t.id for t in self.store.list_tasks())
        self.assertEqual(len(self.ids),4)
        with self.store._transaction() as c:
            snapshot = dict(release_inventory=dict(policy='dw_prelaunch_v1', stories={'a':'ja','b':'en','c':'en'}))
            c.execute("UPDATE x_auto_run SET blacklist_snapshot_json=?", (json.dumps(snapshot),))
            c.execute("UPDATE x_auto_task SET language='ja',scheduled_at_utc='2026-08-12T04:00:00+00:00'")
            c.execute("UPDATE x_auto_task SET language='en' WHERE id=?", (self.ids[-1],))
            c.execute("""UPDATE x_auto_task SET status='retry_wait',claim_phase='selection',
              scheduled_at_utc='2026-08-11T16:00:00+00:00',selected_at_utc='2026-08-11T16:00:00+00:00',
              error_code='x_dw_prelaunch_wait' WHERE id IN (?,?)""",tuple(self.ids[:2]))

    def claim(self, **kw):
        return self.store.claim_next_executable_task(
            worker_id='test',lease_seconds=60,now=self.now,publish_delegated=True,**kw)

    def test_weighted_first_then_retry_then_first(self):
        self.assertEqual(self.claim().task.id, self.ids[3])
        self.assertEqual(self.claim().task.id, self.ids[0])
        self.assertEqual(self.claim().task.id, self.ids[2])
        self.assertEqual(self.claim().task.id, self.ids[1])
        self.assertIsNone(self.claim())

    def test_guards_apply_and_receipt_goes_first(self):
        with self.store._transaction() as c:
            c.execute("UPDATE x_auto_task SET claim_phase='reconcile',unknown_outcome=1 WHERE id=?", (self.ids[0],))
        r = self.claim()
        self.assertEqual((r.claim_phase,r.task.id),('reconcile', self.ids[0]))
        self.assertEqual(self.claim(candidate_guard=lambda i:i!=self.ids[3]).task.id,self.ids[2])

    def test_other_runs_keep_normal_order(self):
        with self.store._transaction() as c:
            c.execute("UPDATE x_auto_run SET blacklist_snapshot_json='{}'")
        self.assertEqual(self.claim().task.id, self.ids[0])

    def test_receipt_only_cannot_claim_new_work(self):
        self.assertIsNone(self.claim(reconcile_only=True))

    def test_no_early_release_or_retargeting(self):
        with self.store._transaction() as c:
            c.execute("UPDATE x_auto_task SET status='ready' WHERE status='pending'")
            c.execute("UPDATE x_auto_task SET next_attempt_at_utc='2026-08-12T00:00:00+00:00' WHERE status='retry_wait'")
        self.assertIsNone(self.claim())


if __name__ == '__main__':
    unittest.main()
