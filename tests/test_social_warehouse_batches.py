import hashlib
import unittest
import zlib
from unittest.mock import Mock, patch

from features.social_analytics import warehouse_refresh as refresh
from tests.test_social_backend_scope import DAY, link


def page(value, **kwargs):
    row = link(cid=value, **kwargs)
    row['effect_source']['adset_id'] = value
    return row


class WarehouseBatches(unittest.TestCase):
    def test_replica_verification_covers_full_keyspace_and_checks_each_batch(self):
        table = refresh.FACT_TABLES['youtube']
        rows = [('v', key, DAY, '2284', b'id', 1, 2, 3, 4, 5, 6, '{}') for key in 'edacb']
        values = {table: rows, refresh.CATALOG_TABLE: []}
        def aggregate(batch):
            checksum = 0
            for row in batch:
                checksum ^= zlib.crc32((row[1] + ':' + hashlib.sha256(b'{}').hexdigest()).encode())
            return dict(table=table, rows=len(batch), checksum=checksum,
                        **{key: len(batch) * n for n, key in enumerate(refresh.METRICS, 1)})
        ordered = sorted(rows)
        valid = [aggregate(ordered[:2]), aggregate(ordered[2:4]), aggregate(ordered[4:]),
                 dict(table=refresh.CATALOG_TABLE, rows=0, checksum=0)]
        reader = Mock()
        reader.query.return_value = valid
        with patch.object(refresh, 'VERIFY_BATCH', 2):
            refresh.verify(reader, 'v', values)
            reader.query.assert_called_once()
            sql, = reader.query.call_args.args
            self.assertEqual([q.split('WHERE version=0x76')[1] for q in sql],
                             [' AND row_key<0x63', ' AND row_key>=0x63 AND row_key<0x65',
                              ' AND row_key>=0x65', ''])
            for bad in (valid[:-1], valid + valid[:1], [dict(valid[0], rows=3)] + valid[1:],
                        [dict(valid[0], checksum=valid[0]['checksum'] ^ 1)] + valid[1:],
                        [dict(valid[0], revenue_cents=11), dict(valid[1], revenue_cents=9)] + valid[2:]):
                reader.query.return_value = bad
                with patch.object(refresh.time, 'monotonic', side_effect=[0, 91]), \
                     self.assertRaisesRegex(RuntimeError, 'replica_verification_failed'):
                    refresh.verify(reader, 'v', values)

    def test_exact_page_ranges_and_once_per_day_coverage(self):
        shared = dict(page('A', date='2026-10-25'), link_type='auto_template')
        shared['publications'].append(dict(date=DAY))
        rows = [shared, shared, page('a'), page('not-yet', date='2026-10-21'),
                page('no-receipt', published=False), dict(page('excluded'), excluded=True),
                dict(page('other-site'), site_id='2310'), link('youtube')]
        sql = refresh.statements(rows, 'facebook', '2049', DAY, DAY, page_batch=1)
        self.assertEqual(len(sql), 3)
        for value, statement in zip(('41', '61'), sql[:-1]):
            self.assertIn('FORCE INDEX(adset_dt)', statement)
            self.assertIn('adset_id IN (CONVERT(0x%s USING utf8mb4))' % value, statement)
            self.assertIn('BINARY adset_id IN (0x%s)' % value, statement)
            self.assertIn('GROUP BY dt,BINARY campaign_id,BINARY adset_id,BINARY ad_id', statement)
            self.assertIn("site_id='2049'", statement)
            self.assertIn('LIMIT 50001', statement)
        self.assertIn('FORCE INDEX(sd)', sql[-1])
        self.assertIn("'coverage'", sql[-1])
        self.assertNotIn('adset_id', sql[-1])
        self.assertEqual(refresh.facebook_page_dates(rows, '2310'), {'A': DAY, 'other-site': '2026-10-19'})
        self.assertEqual(refresh.statements([], 'facebook', '2049', DAY, DAY), sql[-1:])

    def test_timeout_retries_whole_read_once_with_smaller_disjoint_ranges(self):
        rows = [page(str(i)) for i in range(300)]
        windows = [('2026-10-18', '2026-10-18'), (DAY, DAY)]
        reader = Mock()
        reader.query.side_effect = [RuntimeError('source_query_failed_3024'), ['ok']]
        with patch('builtins.print'):
            self.assertEqual(list(refresh.query_batches(reader, rows, 'facebook', '2049', windows, DAY)),
                             [(windows, ['ok'])])
        first, second = [call.args[0] for call in reader.query.call_args_list]
        self.assertEqual((len(first), len(second)), (3, 4))
        self.assertEqual([first[0], first[-1]], [second[0], second[-1]])
        self.assertIn("'coverage'", first[0])
        for row in rows:
            literal = 'CONVERT(0x%s USING utf8mb4)' % row['effect_source']['adset_id'].encode().hex()
            self.assertEqual(sum(s.count(literal) for s in second), 1)

    def test_repeated_timeout_or_other_failure_never_yields_partial_rows(self):
        for platform, site, code, attempts in [('facebook', '2049', 3024, 2),
                                               ('facebook', '2310', 1054, 1), ('x', '2116', 3024, 1)]:
            reader = Mock()
            reader.query.side_effect = RuntimeError('source_query_failed_%d' % code)
            with self.subTest(platform=platform, code=code), patch('builtins.print'):
                with self.assertRaisesRegex(RuntimeError, str(code)):
                    next(refresh.query_batches(reader, [page('A')], platform, site, [(DAY, DAY)], DAY))
                self.assertEqual(reader.query.call_count, attempts)


if __name__ == '__main__':
    unittest.main()
