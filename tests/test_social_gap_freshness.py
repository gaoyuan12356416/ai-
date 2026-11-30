import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from features.socialkit_gap_alert import digest
from features.socialkit_analytics.collector import GatedReader
from features.socialkit_gap_alert.collector import ComparisonUnavailable, warehouse_channel
from features.socialkit_gap_alert.freshness import SourcesNotReady, daily_versions, require_report_versions


class DailyFreshnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.own = self.root / 'warehouse'
        self.sk = self.root / 'socialkit'
        self.own.mkdir()
        self.sk.mkdir()
        self.now = datetime(2026, 11, 30, 3, 30, tzinfo=timezone.utc)
        self.app = {'SOCIAL_ANALYTICS_WAREHOUSE_ROOT': str(self.own)}
        self.write(self.own, 'current', version='w', started_at='2026-11-30T03:05:01Z',
                   generated_at='2026-11-30T03:26:00Z')
        self.write(self.own, 'status', status='complete', version='w')
        self.write(self.sk, 'current', version='s', date_manifest={'2026-11-29': {
            'state': 'complete', 'version': 's', 'refreshed_at': '2026-11-30T03:22:00Z'}})
        self.write(self.sk, 'status', version='s', refresh_status='complete', last_attempt='2026-11-30T03:00:00Z')

    @staticmethod
    def write(folder, name, **data):
        (folder / (name + '.json')).write_text(json.dumps(data), encoding='utf-8')

    def test_morning_runs_required_even_when_old_snapshot_age_is_under_two_hours(self):
        self.assertEqual(daily_versions(self.app, self.sk, self.now), {'socialkit': 's', 'warehouse': 'w'})
        self.write(self.own, 'current', version='w', started_at='2026-11-30T02:05:00Z',
                   generated_at='2026-11-30T02:23:00Z')
        with self.assertRaises(SourcesNotReady):
            daily_versions(self.app, self.sk, self.now)

    def test_failed_or_collecting_run_cannot_send_existing_frozen_package(self):
        folder = self.root / 'digests' / '2026-11-30'
        folder.mkdir(parents=True)
        self.write(folder, 'frozen', card={}, versions={'socialkit': 's', 'warehouse': 'w'})
        for state in ('failed', 'collecting'):
            self.write(self.own, 'status', status=state, version='w2')
            sender = Mock()
            with patch.object(digest, 'ensure_data_mount'), patch.object(digest, 'settings', return_value=self.app):
                with self.assertRaises(SourcesNotReady):
                    digest.run_digest(root=self.root, socialkit_root=self.sk, send=True,
                                      sender=sender, clock=lambda: self.now)
            sender.assert_not_called()

    def test_reject_carried_day_and_obsolete_comparison_file(self):
        self.write(self.sk, 'current', version='s', date_manifest={'2026-11-29': {
            'state': 'complete', 'version': 's0', 'refreshed_at': '2026-11-30T03:22:00Z'}})
        with self.assertRaises(SourcesNotReady):
            daily_versions(self.app, self.sk, self.now)
        with self.assertRaises(SourcesNotReady):
            require_report_versions({'date':'2026-11-30','period':digest.comparison_period('2026-11-30'),
                                     'socialkit':{'version':'s'}, 'warehouse_version':'old'},
                                    {'socialkit':'s','warehouse':'w'}, self.now)

    def test_pending_money_cannot_produce_numeric_group_gap(self):
        e = dict(drama='d', state='no_confirmed_publication', socialkit_revenue_cents=200,
                 own_revenue_cents=50, socialkit_iaa_complete=True, own_iaa_complete=False)
        self.assertEqual(digest.group_gap(digest.totals([e])), '待核实')
        self.assertEqual(digest.group_gap(digest.totals([dict(e, own_iaa_complete=True)])), '$1.50')

    def test_bill_settled_since_successful_snapshot(self):
        path = self.root / 'own.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.executescript('CREATE TABLE catalog(payload); CREATE TABLE effects(platform,dt,payload);')
        manifest = dict(version='w', coverage={'x:2116':['2026-11-29']}, iaa_coverage={})
        with patch('features.social_analytics.routes.query_source_rows',
                   return_value=[dict(ad_events=1, purchase_events=1)]):
            with self.assertRaisesRegex(ComparisonUnavailable, 'own_income_source_stale'):
                warehouse_channel({}, (manifest, path.as_uri()+'?mode=ro'), '2026-11-29', 'x', self.now, False)

    def test_process_env_excludes_report_deadlines(self):
        with patch('features.socialkit_analytics.collector.mysql_settings', return_value={}):
            reader = GatedReader({'SOCIAL_ANALYTICS_QUERY_DEADLINE': 2.5, 'SQL_GATE_JOB_NAME': 'report'})
        self.assertEqual(reader.environment, {'SQL_GATE_JOB_NAME': 'report'})
