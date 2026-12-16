import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from features.social_analytics import facebook, settlement_check as check, warehouse_refresh as job
from features.social_analytics.adapters import CatalogErrors


class CatalogRecovery(unittest.TestCase):
    def test_control_character_check_retains_the_exact_original_range(self):
        for code in range(32):
            with self.assertRaises(facebook.AttributionError):
                facebook.required('a' + chr(code) + 'b')
        for text in ['a b', 'a\x7fb', '剧名', 'a' * 4096]:
            self.assertEqual(facebook.required(text), text)
        for invalid in [' spaced', 'a' * 4097, True, None]:
            with self.assertRaises(facebook.AttributionError):
                facebook.required(invalid)

    def test_interruption_is_safe_to_log(self):
        self.assertEqual(facebook._catalog_error(sqlite3.OperationalError('interrupted')), 'sqlite_interrupted')
        self.assertEqual(facebook._catalog_error(ValueError('private')), 'ValueError')

    @patch('builtins.print')
    @patch.object(job.time, 'sleep')
    @patch.object(job, 'read_catalogs')
    def test_whole_affected_platform_replaced_including_metadata(self, read, sleep, log):
        partial = CatalogErrors()
        partial['facebook:2310'] = 'unavailable'
        partial.source_metadata['facebook:2049'] = 'old'
        fixed = CatalogErrors()
        fixed.source_metadata.update({'facebook:2049': 'new', 'facebook:2310': 'new'})
        old = dict(platform='facebook', source='old')
        ok = dict(platform='tiktok')
        both = [dict(platform='facebook', source=x) for x in ['2049', '2310']]
        read.side_effect = [([old, ok], partial), (both, fixed)]
        rows, errors = job.publication_catalog({})
        self.assertEqual(read.call_args.args[1], ['facebook'])
        self.assertEqual(rows, both + [ok])
        self.assertFalse(errors)
        self.assertEqual(errors.source_metadata, fixed.source_metadata)
        self.assertNotIn('unavailable', str(log.call_args_list))
        sleep.assert_called_once()

    @patch('builtins.print')
    @patch.object(job.time, 'sleep')
    @patch.object(job, 'read_catalogs')
    def test_repeated_failure_aborts_before_source_query(self, read, sleep, log):
        errors = CatalogErrors()
        errors['x:2116'] = 'private'
        read.return_value = ([], errors)
        with self.assertRaisesRegex(RuntimeError, 'publication_catalog_unavailable'):
            job.collect({}, None)
        self.assertEqual(read.call_count, 2)
        self.assertNotIn('private', str(log.call_args_list))


class MorningCheck(unittest.TestCase):
    day = '2026-12-15'
    now = datetime(2026, 12, 16, 2, 40, tzinfo=timezone.utc)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.manifest = dict(started_at='2026-12-16T02:25:00.123456+00:00',
                             coverage={k: [self.day] for k in check.SOURCES},
                             iaa_coverage={k: [self.day] for k in check.SOURCES})

    def reason(self):
        return check.reason_to_refresh(self.manifest, self.now, self.root)

    def test_missed_slot_or_absent_manifest(self):
        self.manifest['started_at'] = '2026-12-16T02:05:00+00:00'
        self.assertEqual(self.reason(), 'missed_settlement')
        self.manifest.clear()
        self.assertEqual(self.reason(), 'missed_settlement')

    def test_site_day_coverage_and_provisional_purchase(self):
        self.assertIsNone(self.reason())
        for field in ('coverage', 'iaa_coverage'):
            for key in check.SOURCES:
                with patch.dict(self.manifest[field], {key: ['2026-12-14']}):
                    self.assertEqual(self.reason(), 'missing_coverage')
        self.manifest['provisional_purchase_days'] = {'x:2116': [self.day]}
        self.assertEqual(self.reason(), 'provisional_purchases')
        self.manifest['provisional_purchase_days'] = {'x:2116': ['2026-12-16']}
        self.assertIsNone(self.reason())

    def test_compare_source_time_not_send_time_and_never_copy_figures(self):
        path = self.root / self.day / 'report.json'
        path.parent.mkdir()
        report = dict(report_date=self.day, quality=dict(complete=True),
                      generated_at='2026-12-16T02:35:00+00:00',
                      count_source={'2310': dict(last_update_utc='2026-12-16 02:23:53')})
        path.write_text(json.dumps(report))
        self.assertIsNone(self.reason())
        report['count_source']['2049'] = dict(last_update_utc='2026-12-16 02:29:00')
        path.write_text(json.dumps(report))
        self.assertEqual(self.reason(), 'late_counts')
        self.assertEqual(json.loads(path.read_text()), report)
        report['quality']['complete'] = False
        path.write_text(json.dumps(report))
        self.assertIsNone(self.reason())

    @patch('builtins.print')
    @patch.object(check, 'start', return_value={'state': 'running'})
    @patch.object(check, 'current_snapshot')
    @patch.object(check, 'reason_to_refresh')
    def test_no_second_job_for_ready_data(self, reason, current, start, log):
        reason.side_effect = [None, 'missed_settlement']
        check.main()
        start.assert_not_called()
        check.main()
        start.assert_called_once_with(*check.REPORTS['social'])
