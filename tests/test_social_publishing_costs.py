import copy
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from features.social_analytics import cost_snapshot, publishing_costs, report, prepared_views
from tests.test_social_analytics import catalog, metric, DAY


class UnitCosts(unittest.TestCase):
    def report(self, catalog_rows, records, **query):
        params = report.parameters(dict(start=[DAY], end=[DAY], platform=['x'], **query))
        return report.summarize(catalog_rows, [metric('x', cents=1000)],
                                dict(tenant_key='t', user_id='alice', role='user'), params, DAY,
                                cost_data=dict(version='cost-v1', records=records))

    def test_duplicate_receipts_weighted_cost_income_acl_and_csv(self):
        facts = [dict(id='x:post:' + str(i), date=DAY, kind='post') for i in range(3)]
        first = catalog('x', publications=facts, publish_template='x:1')
        foreign = catalog('x', campaign='foreign', tenant='other', publications=[dict(id='foreign', date=DAY, kind='post')])
        data = {f['id']: dict(api_microusd=200000, traffic_bytes=1024 ** 3) for f in facts}
        data['foreign'] = dict(api_microusd=999999999, traffic_bytes=999999999999)
        result = self.report([first, dict(first, link_id='duplicate'), foreign], data, group_by=['publish_template'])
        total = result['totals']
        self.assertEqual(total['published_count'], 3)
        self.assertEqual(total['cost_per_publish'], .32)
        self.assertEqual(total['revenue_per_publish'], 3.3333)
        self.assertEqual(total['cost_status'], 'estimated')
        csv = report.csv_export(result).decode('utf-8-sig')
        self.assertIn('单次发布成本', csv)
        self.assertIn('0.32', csv)
        self.assertIn('含历史帖子贡献', csv)

    def test_missing_components_not_zero_and_zero_denominator(self):
        f = dict(id='x:post:1', date=DAY, kind='post')
        row = catalog('x', publications=[f])
        result = self.report([row], {f['id']: dict(api_microusd=200000, traffic_bytes=None)})
        self.assertEqual(result['totals']['cost_per_publish'], .2)
        self.assertEqual(result['totals']['cost_status'], 'partial')
        self.assertIn('0/1', result['totals']['cost_note'])
        absent = self.report([row], {})['totals']
        self.assertIsNone(absent['cost_per_publish'])
        self.assertEqual(absent['cost_status'], 'unavailable')
        zero = self.report([catalog('x')], {})['totals']
        self.assertIsNone(zero['cost_per_publish'])
        self.assertIsNone(zero['revenue_per_publish'])

    def test_period_filters_do_not_charge_historical_publications(self):
        old = dict(id='old', date='2026-10-18', kind='post')
        row = catalog('x', publications=[old])
        result = self.report([row], {'old': dict(api_microusd=200000, traffic_bytes=1024 ** 3)})
        self.assertEqual(result['totals']['revenue'], 10)
        self.assertEqual(result['totals']['cost_microusd'], 0)
        self.assertIsNone(result['totals']['revenue_per_publish'])

    def test_cost_sort_and_sub_cent_precision(self):
        params = report.parameters(dict(start=[DAY], end=[DAY], sort=['cost_per_publish']))
        rows = [dict(cost_per_publish=None), dict(cost_per_publish=.0001), dict(cost_per_publish=.012)]
        result = report.table_view(rows, params)
        self.assertEqual([r['cost_per_publish'] for r in result['rows']], [.012, .0001, None])
        value = publishing_costs.increments('p', {'records': {'p': {'traffic_bytes': 1024 ** 2}}})
        self.assertEqual(value['traffic_cost_microusd'], 117)

    def test_cost_snapshot_change_invalidates_prepared_view(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        manifest = {'version': 'warehouse', 'generated_at': now.isoformat()}
        value = {'meta': {'warehouse_version': 'warehouse', 'snapshot_stale': False, 'cost_snapshot_version': 'old'}}
        with patch.object(publishing_costs, 'snapshot', return_value={'version': 'new'}):
            self.assertIsNone(prepared_views.present(value, manifest, {}, False, now))
        with patch.object(publishing_costs, 'version', return_value='old'):
            a = prepared_views.directory_for('/tmp', 'warehouse', now.date())
        with patch.object(publishing_costs, 'version', return_value='new'):
            b = prepared_views.directory_for('/tmp', 'warehouse', now.date())
        self.assertNotEqual(a, b)


class ReadOnlyCollector(unittest.TestCase):
    def test_private_mirror_validates_and_keeps_previous_on_bad_input(self):
        records = {'x:post:1': {'api_microusd': 200000, 'traffic_bytes': 1024}}
        value = {'schema': 1, 'version': publishing_costs.content_version(records, {}), 'records': records, 'errors': {}}
        raw = json.dumps(value).encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'current.json'
            result = publishing_costs.accept_snapshot(io.BytesIO(raw), len(raw), hashlib.sha256(raw).hexdigest(), path)
            self.assertEqual(result['version'], value['version'])
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                publishing_costs.accept_snapshot(io.BytesIO(raw), len(raw), 'bad', path)
            self.assertEqual(path.read_bytes(), before)
            with self.assertRaises(ValueError):
                publishing_costs.accept_snapshot(io.BytesIO(raw), 33 * 1024 ** 2, '', path)

    def test_relay_dedup_source_fee_share_unknown_and_failed_source_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'x.sqlite3'
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript('''
                    CREATE TABLE x_post_queue(id,preflight_size,account_id,delivery_mode,status);
                    CREATE TABLE x_post_publish_log(queue_id,x_post_id,post_text,status,unknown_outcome);
                    CREATE TABLE x_post_repost_ledger(queue_id,source_post_id,status,unknown_outcome);
                    INSERT INTO x_post_queue VALUES(1,1073741824,'a','premium_relay_repost','published');
                    INSERT INTO x_post_queue VALUES(2,1073741824,'b','premium_relay_repost','published');
                    INSERT INTO x_post_queue VALUES(3,1073741824,'c','direct','published');
                    INSERT INTO x_post_publish_log VALUES(1,'source','visit https://example.com','published',0);
                    INSERT INTO x_post_publish_log VALUES(2,'source','visit https://example.com','published',0);
                    INSERT INTO x_post_publish_log VALUES(3,'unknown','visit https://example.com','published',1);
                    INSERT INTO x_post_repost_ledger VALUES(1,'source','reposted',0);
                    INSERT INTO x_post_repost_ledger VALUES(2,'source','reposted',0);
                ''')
            before = path.read_bytes()
            data = cost_snapshot.collect({'x': str(path), 'x_tag': str(path), 'youtube': str(Path(directory) / 'absent')})
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(len(data['records']), 2)
            self.assertEqual(sum(r['api_microusd'] for r in data['records'].values()), 230000)
            self.assertEqual(sum(r['traffic_bytes'] for r in data['records'].values()), 1024 ** 3)
            self.assertIn('youtube', data['errors'])
            target = Path(directory) / 'current.json'
            cost_snapshot.write_snapshot(target, data)
            self.assertEqual(publishing_costs.snapshot(target)['version'], data['version'])

    def test_fee_uses_post_body_not_tracking_url_and_invalid_size_missing(self):
        self.assertEqual(cost_snapshot.post_fee('https://example.com'), 200000)
        self.assertEqual(cost_snapshot.post_fee('hello'), 15000)
        self.assertIsNone(cost_snapshot.post_fee(None))
        self.assertIsNone(cost_snapshot.positive_size(0))
        self.assertIsNone(cost_snapshot.positive_size(True))


if __name__ == '__main__':
    unittest.main()
