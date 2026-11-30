import unittest

from features.social_analytics.bill_income import daily_campaign_bills, window


class BillSliceTests(unittest.TestCase):
    def test_disjoint_ranges_and_rounding_after_reassembly(self):
        day = '2026-11-29'
        start, stop = window(day)

        def read(statements):
            if "DIV 512" in statements[0]:
                return [dict(event='ad_revenue', ts=start, pk=k * 512, n=512) for k in range(5)]
            self.assertEqual(len(statements), 4)
            self.assertIn("event_name='af_purchase'", statements[0])
            self.assertIn(f"event_time={start} AND id<1024", statements[1])
            self.assertIn(f"event_time={start} AND id>=1024 AND id<2048", statements[2])
            self.assertIn(f"event_time={start} AND id>=2048", statements[3])
            for sql in statements:
                self.assertIn(f"event_time >= {start} AND event_time < {stop}", sql)
            row = dict(campaign_id='A', adset_id='P', ad_id='m', iaa_usd_1e4=49,
                       iap_usd_1e4=-49, ad_events=1, purchase_events=1, updated_at='01')
            return [row, dict(row, updated_at='02'), dict(row, ad_id='M')]

        rows = daily_campaign_bills(read, day, '2049')
        self.assertEqual([(r['iap_cents'], r['iaa_cents'], r['ad_events'], r['updated_at'])
                          for r in rows], [(-1, 1, 2, '02'), (0, 0, 1, '01')])
