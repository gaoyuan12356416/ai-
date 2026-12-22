import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from features.social_analytics import warehouse_incremental as inc, warehouse_refresh as job
from features.social_analytics.adapters import CatalogErrors
from features.social_analytics.warehouse_reader import connect
from tests.test_social_backend_scope import link, metric


OLD, DAY, TODAY = '2026-12-11', '2026-12-14', '2026-12-15'
SITE = 'facebook:2049'


class IncrementalRefresh(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.catalog = [link(date=OLD), link(cid='7', published=False)]
        old = dict(catalog=self.catalog, metrics=[metric(date=OLD), metric(date=DAY), metric(cid='7', date=DAY)],
                   titles={'drama': {'drama_english_status': 'matched', 'drama_english_name': 'Old title'}})
        self.old = job.table_rows(old, 'v1')
        self.manifest = dict(version='v1', start=OLD, end=TODAY, database='snapshots/v1.sqlite3',
                             coverage={SITE: [OLD, DAY]}, iaa_coverage={SITE: [OLD]},
                             tables={k: len(v) for k, v in self.old.items()})
        job.snapshot(self.root, 'v1', old, self.manifest)
        job.atomic_json(self.root / 'current.json', self.manifest)
        self.reader = Mock()
        self.reader.query.return_value = [self.manifest]

    def base(self):
        return inc.verified_base(self.root, self.reader)

    def recent(self):
        return dict(start=DAY, end=TODAY, coverage={SITE: [DAY, TODAY]}, iaa_coverage={SITE: [DAY]},
                    catalog=self.catalog, metrics=[metric(cents=321, date=DAY, iaa_cents=21)], titles={})

    def test_settlement_replaces_provisional_and_absent_keys_without_double_count(self):
        base = self.base()
        self.assertEqual(base.plan(self.catalog, TODAY), DAY)
        data = self.recent()
        base.extend(data)
        self.assertEqual((data['start'], data['coverage'][SITE], data['iaa_coverage'][SITE]),
                         (OLD, [OLD, DAY, TODAY], [OLD, DAY]))
        values = job.table_rows(data, 'v2')
        for table, rows in values.items():
            blocks, changed = base.partition(table, rows)
            copied = [('v2', *r[1:]) for lo, hi, skip in blocks for r in self.old[table]
                      if lo <= r[1] <= hi and r[1] not in skip]
            self.assertCountEqual(copied + changed, rows)
        self.assertEqual(len(values[job.FACT_TABLES['facebook']]), 2)
        file = job.snapshot(self.root, 'v2', data, dict(version='v2'), verified=values)
        with closing(connect(file)) as db:
            rows = [json.loads(r[0]) for r in db.execute('SELECT payload FROM effects ORDER BY dt')]
            self.assertEqual([r['revenue_cents'] for r in rows], [100, 321])
            self.assertEqual(rows[1]['iaa_cents'], 21)
            self.assertEqual(db.execute('SELECT count(*) FROM catalog').fetchone()[0], 2)

    def test_backdated_publications_manual_links_removals_and_outage(self):
        for catalog, end, expected in [
            (self.catalog + [link(cid='8', date='2026-12-12')], TODAY, '2026-12-12'),
            (self.catalog + [link('youtube', cid='8', manual=True, published=False, date=OLD)], TODAY, OLD),
            (self.catalog[:1], TODAY, DAY), (self.catalog[1:], TODAY, OLD),
            (self.catalog, '2026-12-20', TODAY),
        ]:
            with self.subTest(end=end, expected=expected):
                self.assertEqual(self.base().plan(catalog, end), expected)

    def test_pool_relabel_rekeys_evidence_without_reopening_unchanged_effects(self):
        auto = dict(link('youtube', date=OLD), publish_template='youtube_auto',
                    publish_template_label='YouTube 自动发布')
        pool = dict(auto, publish_template='youtube_global_pool', publish_template_label='YouTube 全局素材池')
        source = dict(catalog=[auto], metrics=[metric('youtube', date=OLD)], titles={})
        original = job.table_rows(source, 'before')
        manifest = dict(self.manifest, version='before', tables={t: len(v) for t, v in original.items()})
        path = job.snapshot(self.root, 'before', source, manifest)
        base = inc.Baseline(manifest, path)
        self.assertEqual(base.plan([pool], TODAY), DAY)
        data = self.recent()
        data.update(catalog=[pool], metrics=[])
        base.extend(data)
        self.assertEqual(data['metrics'], source['metrics'])
        new = job.table_rows(data, 'after')
        for table in (job.CATALOG_TABLE, job.PUBLICATION_TABLE):
            blocks, changed = base.partition(table, new[table])
            self.assertEqual(list(blocks), [])
            self.assertEqual(changed, new[table])
            self.assertNotEqual(new[table][0][1], original[table][0][1])
        for edits in (dict(owner='other'), dict(key=('other', '')), dict(publications=[]),
                      dict(tenant='other'), dict(channel='other'), dict(excluded=True)):
            self.assertEqual(inc.Baseline(manifest, path).plan([dict(pool, **edits)], TODAY), OLD)

    def test_mismatched_database_or_snapshot_fails_closed(self):
        self.reader.query.return_value = [dict(self.manifest, version='v0')]
        with self.assertRaisesRegex(RuntimeError, 'not_verified'):
            self.base()
        bad = dict(self.manifest, tables={})
        job.atomic_json(self.root / 'current.json', bad)
        self.reader.query.return_value = [bad]
        with self.assertRaisesRegex(RuntimeError, 'snapshot_mismatch'):
            self.base()

    def test_regressed_coverage_and_truncated_base_abort(self):
        base = self.base()
        base.plan(self.catalog, TODAY)
        with self.assertRaisesRegex(RuntimeError, 'coverage_regressed'):
            base.extend(dict(self.recent(), coverage={SITE: [TODAY]}))
        base.manifest['iaa_coverage'][SITE].append(DAY)
        with self.assertRaisesRegex(RuntimeError, 'coverage_regressed'):
            base.extend(dict(self.recent(), iaa_coverage={SITE: []}))
        base.keys[job.CATALOG_TABLE].clear()
        with self.assertRaisesRegex(RuntimeError, 'count_mismatch'):
            base.extend(self.recent())

    def test_copy_blocks_are_bounded_and_skip_withdrawn_rows(self):
        keys = set(range(3067))
        blocks = list(inc.clone_batches(keys, keys - {20, 1008} - set(range(2000, 3000))))
        self.assertEqual(blocks, [(0, 999, [20]), (1000, 1999, [1008]), (3000, 3066, [])])

    def test_entirely_unchanged_table_is_copied_without_empty_insert(self):
        base = self.base()
        base.plan(self.catalog, TODAY)
        data = self.recent()
        base.extend(data)
        rows = job.table_rows(data, 'v2')
        writer = object.__new__(job.Writer)
        writer.db = Mock()
        writer.write_batch = Mock()
        with patch('builtins.print'):
            writer.write({job.CATALOG_TABLE: rows[job.CATALOG_TABLE]}, baseline=base)
        call, = writer.write_batch.call_args_list
        self.assertTrue(call.kwargs['clone'])
        sql, args = call.args
        self.assertEqual(args[:2], ('v2', 'v1'))
        self.assertIn('FORCE INDEX(PRIMARY)', sql)
        self.assertIn('LIMIT 1000', sql)
        self.assertEqual(sql.count('ads_ai.' + job.CATALOG_TABLE), 2)
        with self.assertRaises(ValueError):
            writer.write({'other': []}, baseline=base)

    def test_recent_reader_only_reads_two_days_and_uses_settled_income(self):
        def batches(reader, catalog, platform, site, windows, first):
            self.assertEqual(windows[0][0], DAY)
            self.assertEqual(windows[-1][1], TODAY)
            rows = [dict(kind='coverage', date=DAY, site_id=site)]
            if site == '2049':
                rows.append(metric(cents=987, date=DAY, kind='metric'))
            yield windows, rows

        def bills(query, day, site):
            self.assertIn(day, (DAY, TODAY))
            if day == DAY and site == '2049':
                return [metric(date=DAY, purchase_events=1, ad_events=1, iap_cents=300, iaa_cents=21)]
            return []

        base = self.base()
        with patch.object(job, 'read_catalogs', return_value=(self.catalog, CatalogErrors())), \
             patch('features.social_analytics.publish_templates.freeze_labels'), \
             patch.object(job, 'query_batches', batches), patch.object(job, 'daily_campaign_bills', bills), \
             patch.object(job, 'collect_titles') as titles, patch('builtins.print'):
            data = job.collect({}, self.reader, end=TODAY, baseline=base)
            titles.assert_not_called()
        base.extend(data)
        self.assertEqual(data['titles']['drama']['drama_english_name'], 'Old title')
        self.assertEqual(len(data['coverage']), 5)
        self.assertEqual({row['date']: row['revenue_cents'] for row in data['metrics']}, {OLD: 100, DAY: 321})

    def test_late_purchase_feed_marks_only_the_site_and_day_using_provisional_income(self):
        def batches(reader, catalog, platform, site, windows, first):
            yield windows, [dict(kind='coverage', date=DAY, site_id=site), metric(date=DAY, kind='metric')]

        def bills(query, day, site, *, provisional_purchases=False):
            if day != DAY:
                return []
            if provisional_purchases:
                return [metric(date=DAY, purchase_events=1, ad_events=0, iap_cents=130, iaa_cents=0)]
            return [metric(date=DAY, purchase_events=0, ad_events=1, iap_cents=0, iaa_cents=42)]

        with patch.object(job, 'read_catalogs', return_value=(self.catalog, CatalogErrors())), \
             patch.object(job, 'PLATFORMS', {'facebook': {'sources': [{'site_id': '2049'}]}}), \
             patch('features.social_analytics.publish_templates.freeze_labels'), \
             patch.object(job, 'query_batches', batches), patch.object(job, 'daily_campaign_bills', bills), \
             patch('builtins.print'):
            data = job.collect({}, self.reader, end=TODAY, baseline=self.base())
        self.assertEqual(data['provisional_purchase_days'], {SITE: [DAY]})
        self.assertEqual(data['iaa_coverage'], {SITE: [DAY]})
        self.assertEqual(data['metrics'][0]['revenue_cents'], 172)


if __name__ == '__main__':
    unittest.main()
