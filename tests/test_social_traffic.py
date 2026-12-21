"""Report observed clicks and views through the snapshot, API, cache and CSV."""
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone

from features.gpu_offload.reports import render
from features.social_analytics import warehouse_refresh, warehouse_reader, prepared_views
from tests.test_social_analytics import ACTOR, catalog, metric

OK, CUT, GAP = '2026-12-17', '2026-12-18', '2026-12-20'


class LandingTraffic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.publish('first')

    def publish(self, version, restored=False):
        catalog_rows, facts, coverage = [], [], {}
        for platform, site, cid in [('youtube', '2284', 'v'), ('youtube', '2284', 's'), ('x', '2116', 'x')]:
            catalog_rows.append(catalog(platform, cid, date=OK, youtube_shorts=cid == 's', publications=[
                dict(id=platform + ':' + cid, date=OK, kind='post' if platform == 'x' else 'video')]))
            coverage[platform + ':' + site] = [OK, CUT, GAP]
            for day in (OK, CUT, GAP):
                if cid == 's':
                    amounts = (0, 0, 1)
                elif cid == 'x' or restored or day == OK:
                    amounts = (700, 1100, 100)
                elif day == CUT:
                    amounts = (300, 500, 100)
                else:
                    amounts = (1, 10, 100)
                facts.append(metric(platform, cid, date=day, site_id=site, clicks=amounts[0], views=amounts[1],
                                    installs=amounts[2], cents=201))
        manifest = dict(version=version, start=OK, end=GAP, database='snapshots/' + version + '.sqlite3',
                        generated_at=datetime.now(timezone.utc).isoformat(),
                        coverage=coverage, iaa_coverage=coverage)
        warehouse_refresh.snapshot(self.root, version, dict(catalog=catalog_rows, metrics=facts, titles={}), manifest)
        (self.root / 'current.json').write_text(json.dumps(manifest))

    def get(self, start=GAP, end=GAP, extra='&platform=youtube&platform=x', groups='date,platform', export=False,
            actor=ACTOR):
        path = 'export.csv' if export else 'report'
        url = ('/api/social-analytics/' + path + '?start=' + start + '&end=' + end +
               '&group_by=' + groups + '&sort=clicks&ranking_metric=clicks' + extra)
        r = render(self.root, actor, url)
        self.assertEqual(r.status, 200)
        if export:
            return list(csv.DictReader(io.StringIO(r.body.decode('utf-8-sig'))))
        return json.loads(r.body)

    def test_low_and_zero_traffic_are_kept_in_totals_and_rankings(self):
        result = self.get()
        self.assertNotIn('traffic_incomplete_dates', result['meta'])
        self.assertTrue(result['quality']['complete'])
        self.assertEqual([row['platform'] for row in result['ranking']], ['x', 'youtube'])
        self.assertEqual([(row['clicks'], row['views']) for row in result['rows']], [(700, 1100), (1, 10)])
        self.assertEqual(result['rows'][1]['install_rate'], 10000)
        self.assertEqual(result['totals']['clicks'], 701)
        self.assertEqual(result['totals']['views'], 1110)
        self.assertEqual(result['totals']['installs'], 200)
        self.assertEqual(result['totals']['install_rate'], 28.53)
        self.assertEqual(result['totals']['revenue_cents'], 402)
        shorts = self.get(extra='&platform=youtube_shorts')
        self.assertEqual((shorts['totals']['clicks'], shorts['totals']['views']), (0, 0))
        self.assertIsNone(shorts['totals']['install_rate'])
        self.assertEqual(shorts['ranking'][0]['clicks'], 0)
        other = self.get(actor=dict(ACTOR, role='user', user_id='bob'))
        self.assertFalse(other['rows'])
        self.assertEqual(other['totals']['clicks'], 0)
        self.publish('next', restored=True)
        fixed = self.get()
        self.assertEqual(fixed['totals']['clicks'], 1400)
        self.assertEqual(fixed['totals']['revenue_cents'], result['totals']['revenue_cents'])

    def test_mixed_days_csv_and_prepared(self):
        normal, low = self.get(start=OK, end=CUT, extra='&platform=youtube', export=True)
        self.assertEqual(normal['落地页点击'], '700')
        self.assertEqual(low['落地页点击'], '300')
        self.assertEqual(low['落地页访问'], '500')
        self.assertEqual(low['点击安装率（%）'], '33.33')
        self.assertNotIn('本组已回传点击（含正常日期）', low)
        self.assertEqual(self.get(start=OK, end=CUT, extra='&platform=youtube', groups='platform')
                         ['totals']['clicks'], 1000)
        app = dict(SOCIAL_ANALYTICS_WAREHOUSE_ROOT=self.root, SOCIAL_ANALYTICS_BUILDING_VIEWS=True)
        query = dict(start=[OK], end=[CUT], group_by=['date,platform'])
        report = warehouse_reader.build_report(app, ACTOR, query)
        directory = prepared_views.directory_for(self.root, 'first', datetime.now(timezone.utc).date())
        directory.mkdir(parents=True)
        prepared_views.view_path(directory, ACTOR, OK, CUT, ['date', 'platform']).write_bytes(
            prepared_views.pack_report(report))
        response = self.get(start=OK, end=CUT, extra='')
        self.assertEqual([day['views'] for day in response['trend']], [2200, 1600])
        self.assertTrue(any(row['clicks'] == 300 for row in response['ranking']))

    def test_missing_source_day_stays_unknown(self):
        missing = self.get(start='2026-12-19', end='2026-12-19', extra='&platform=youtube')
        self.assertEqual(missing['quality']['missing_dates'], ['2026-12-19'])
        self.assertIsNone(missing['totals']['clicks'])
        self.assertIsNone(missing['totals']['views'])
