"""No live publisher. Use both broker-shaped origins and a real SQLite join."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.x_posts.service import XPostError
from features.x_tag_publish import hit_timing as gate


class FrozenGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'fixture.sqlite3'
        self.release = datetime(2026, 12, 12, 23, 50, tzinfo=timezone.utc)
        self.slot = self.release + timedelta(minutes=30)
        self.queue = dict(manual_run_id=1, account_id='a', material_id='101')
        self.post = SimpleNamespace(db_path=self.db, get_queue=lambda _: self.queue)
        self.timing = dict(policy='template_release_time_v1', publish_at_utc=self.release.isoformat())
        self.origin = dict(account_id='a', material_id=101, task_status='ready', unknown_outcome=0,
                           selection_json=json.dumps(dict(hit_publish_timing=self.timing)),
                           schedule_policy=gate.TARGET_POLICY, run_policy=gate.TARGET_POLICY,
                           run_status='running', scheduled_at_utc=self.slot.isoformat(),
                           account_slot=self.slot.isoformat().replace('+00:00', 'Z'))
        with sqlite3.connect(self.db) as conn:
            conn.executescript("""
                CREATE TABLE x_post_manual_run(id,trigger_source,external_task_key);
                INSERT INTO x_post_manual_run VALUES(1,'auto_template','x-auto-task-3');
                CREATE TABLE x_auto_task(id,run_id,account_id,material_id,status,selection_json,
                    schedule_policy,scheduled_at_utc,unknown_outcome);
                CREATE TABLE x_auto_run(id,status,schedule_policy,blacklist_snapshot_json);
            """)
            conn.execute('INSERT INTO x_auto_task VALUES(3,4,:account_id,:material_id,:task_status,'
                         ':selection_json,:schedule_policy,:scheduled_at_utc,:unknown_outcome)', self.origin)
            conn.execute('INSERT INTO x_auto_run VALUES(4,?,?,?)', ('running', gate.TARGET_POLICY,
                         json.dumps({'target_random': {'account_times': {'a': self.origin['account_slot'], 'b': 'private'}}})))
        conn.close()

    def check(self, expected=None, *, now=None, **changes):
        with patch.object(gate, '_origin_reader', return_value=dict(self.origin, **changes)):
            try:
                gate.assert_due('', self.post, 1, now or self.slot)
            except XPostError as exc:
                self.assertEqual(exc.code, expected)
            else:
                self.assertIsNone(expected)

    def test_cross_day_and_broker_projection(self):
        gate.assert_due(self.db.as_uri(), self.post, 1, self.slot)
        with sqlite3.connect(self.db) as c:
            c.row_factory = sqlite3.Row
            self.assertEqual(gate.origin_for_publisher(c.execute(gate.ORIGIN_SQL, (3,)).fetchone()), self.origin)
        c.close()
        self.check()
        self.check(now=self.slot + timedelta(seconds=1))
        self.check('x_auto_hit_not_due', now=self.slot - timedelta(seconds=1))
        self.check('x_auto_hit_not_due', now=self.release - timedelta(seconds=1))

    def test_release_is_later_or_equal(self):
        for minutes in (0, -30):
            args = dict(scheduled_at_utc=self.release.isoformat(),
                        account_slot=(self.release + timedelta(minutes=minutes)).isoformat())
            self.check(now=self.release, **args)
            self.check('x_auto_hit_not_due', now=self.release - timedelta(seconds=1), **args)

    def test_invalid_slot_and_mutated_due(self):
        for value in (None, '', 'bad', '2026-12-13T00:20:00', self.release.isoformat()):
            self.check('x_auto_hit_timing_invalid', account_slot=value)
        for t in (self.release, self.slot + timedelta(seconds=1)):
            self.check('x_auto_hit_timing_invalid', scheduled_at_utc=t.isoformat())
        self.check('x_auto_hit_timing_invalid', run_policy='')
        self.check('x_auto_hit_timing_invalid', schedule_policy='')

    def test_closed_or_uncertain_or_different_owner(self):
        for status in ('unknown', 'canceled', 'published', 'failed', 'skipped'):
            self.check('x_auto_hit_origin_invalid', task_status=status)
        self.check('x_auto_hit_origin_invalid', unknown_outcome=1)
        self.check('x_auto_hit_origin_invalid', account_id='b')
        self.check('x_auto_hit_origin_invalid', material_id=102)
        self.check('x_auto_run_terminated', run_status='canceled')

    def test_regular_tasks_and_old_policy(self):
        self.check(selection_json='{}')
        self.check('x_auto_hit_timing_invalid', schedule_policy='', run_policy='')
        self.check(schedule_policy='', run_policy='', scheduled_at_utc=self.release.isoformat())
        self.queue['manual_run_id'] = None
        self.check(now=self.release)
