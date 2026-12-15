import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from features.social_analytics import report, warehouse_reader as reader, warehouse_refresh
from features.social_analytics.backend_scope import restrict
from features.social_analytics.read_index import DailyEffects, PeriodIndex, read_catalog
from tests.test_social_backend_scope import link, metric, DAY


class IndexedViews(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        old = dict(link(), link_type='auto_template')
        delayed = link(cid='delayed')
        delayed['publications'][0]['date'] = DAY
        conflict = link(cid='early')
        other = dict(link(cid='early2', owner='bob'), publications=conflict['publications'])
        rows = [old, delayed, conflict, other, link('x', 'x1', date=DAY),
                link('youtube', 'manual', published=False, manual=True, date=DAY),
                dict(link(cid='private', date=DAY), tenant='other')]
        facts = [metric(site_id='2310'), metric(cid='delayed'), metric('x', 'x1'),
                 metric('youtube', 'manual'), metric(cid='private', cents=900)]
        path = warehouse_refresh.snapshot(self.root, 'v1', dict(catalog=rows, metrics=facts, titles={}), {})
        self.snapshot = ({'version': 'v1'}, path)
        self.db = reader.connect(path)
        self.addCleanup(self.db.close)
        self.rows = read_catalog(self.db)
        self.index = PeriodIndex(self.rows, DAY)
        self.actor = dict(tenant_key='tenant', role='admin', user_id='admin')

    def test_same_results_as_full_scan_including_past_conflicts_and_old_links(self):
        effects = DailyEffects()
        for groups in ['date,platform', 'date,platform,drama', 'owner,platform', 'publish_template']:
            for filters in [{}, {'platform': ['facebook']}, {'owner': ['owner']}, {'platform': ['x', 'youtube']}]:
                params = report.parameters(dict(start=[DAY], end=[DAY], group_by=[groups], **filters))
                selected, _, _, _ = restrict([r for r in self.rows if r['platform'] in params['platforms']], [], DAY)
                metrics = [json.loads(r[0]) for r in self.db.execute(
                    'SELECT payload FROM effects ORDER BY platform, dt, row_key')]
                for actor in (self.actor, dict(self.actor, role='user', user_id='owner'),
                              dict(self.actor, tenant_key='other')):
                    with self.subTest(groups=groups, filters=filters, actor=actor):
                        expected = report.summarize(selected, metrics, actor, params, 'test')
                        actual = report.summarize(self.index.events(params), effects.read(self.db, self.snapshot, params),
                                                  actor, params, 'test', ownership=self.index.ownership, indexed=True)
                        self.assertEqual(actual, expected)
                        self.assertEqual(report.csv_export(actual), report.csv_export(expected))
        params = report.parameters(dict(start=[DAY], end=[DAY], group_by=['date,platform']))
        self.assertLess(len(self.index.events(params)), len(self.index.rows))

    def test_day_cache_reuse_version_isolation_and_bounded_size(self):
        effects = DailyEffects(limit=3)
        params = report.parameters(dict(start=[DAY], end=[DAY], platform=['facebook']))
        original = list(effects.read(self.db, self.snapshot, params))
        self.assertEqual(len(original), 3)
        with patch.object(effects, '_load', side_effect=AssertionError):
            self.assertEqual(list(effects.read(self.db, self.snapshot, params)), original)
        with patch.object(effects, '_load', wraps=effects._load) as load:
            list(effects.read(self.db, ({'version': 'new'}, self.snapshot[1]), params))
            self.assertEqual(load.call_count, 1)
            self.assertEqual((len(effects.days), effects.size), (1, 3))

    def test_bad_day_is_not_cached_or_served_as_zero(self):
        effects = DailyEffects()
        params = report.parameters(dict(start=[DAY], end=[DAY], platform=['facebook']))
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE effects(platform,dt,row_key,payload)')
            db.executemany('INSERT INTO effects VALUES (?,?,?,?)',
                           [('facebook', DAY, i, json.dumps(metric(clicks=count))) for i, count in enumerate([1, -1])])
            with self.assertRaises(report.ReportError):
                list(effects.read(db, self.snapshot, params))
            self.assertFalse(effects.days)

    def test_full_index_can_serve_subset_but_not_future_or_other_version(self):
        full = reader.period_index(self.root, self.snapshot, list(report.PLATFORMS), DAY)
        self.assertIs(reader.period_index(self.root, self.snapshot, ['facebook'], DAY), full)
        prior = reader.period_index(self.root, self.snapshot, ['facebook'], '2026-10-19')
        self.assertNotIn(('facebook', '2049', 'delayed'), prior.ownership[1])
        updated = reader.period_index(self.root, ({'version': 'v2'}, self.snapshot[1]), ['facebook'], DAY)
        self.assertIsNot(updated, full)
