import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from features.social_analytics import routes, tiktok_language as lang, warehouse_reader, warehouse_refresh
from features.social_analytics.backend_scope import restrict
from features.social_analytics.report import csv_export
from features.social_analytics.tiktok_scope import UNASSIGNED, stamp_site_tenant
from features.social_analytics.warehouse_incremental import Baseline
from features.social_analytics.warehouse_schema import FACT_TABLES, fact_key
from tests.test_social_tiktok_warehouse import effect, receipt, ADMIN, SETTING

DAY = '2026-12-16'
STAMP = int(datetime(2026, 12, 16, 2, tzinfo=timezone.utc).timestamp())


class TikTokLanguages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = dict(SOCIAL_ANALYTICS_WAREHOUSE_ROOT=str(self.root))
        self.path = self.root / 'events.db'
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""CREATE TABLE tt_outbound(token,file_key,offset);
                CREATE TABLE event(file_key,offset,stamp,mode,kind,source,content);
                INSERT INTO event VALUES('x',1,'2026-12-16T01:00:00Z','generic_fallback','featured_open','Featured','de-id');
                INSERT INTO event VALUES('x',2,'2026-12-16T01:00:00Z','generic_fallback','continue','Search','fr-id');
                INSERT INTO event VALUES('x',3,'2026-12-16T01:00:00Z','published_clone','continue','Search','fr-id');""")
            db.executemany("INSERT INTO tt_outbound VALUES(?,'x',?)", [(k*24,i) for i,k in enumerate('abc',1)])
            db.commit()
        self.catalog = stamp_site_tenant([receipt('5', 'verified', 'alice')], SETTING)
        self.reader = Mock()
        self.reader.query.side_effect = self.query
        self.bills = []
        self.drama = [dict(id='de-id', language='de'), dict(id='fr-id', language='fr'),
                      dict(id='hu-id', language='hu', title='Drama HU')]

    def query(self, sql):
        return self.drama if 'ads_drama_info' in sql[0] else self.bills

    def bill(self, key, event, units=0, **kw):
        values = dict(day=DAY, t0=0, campaign='None', event=event, source='', payer=key,
                      installed=STAMP, ts=STAMP, units=units, label='-tl2-'+key*24 if key else '')
        self.bills.append(dict(values, **kw))

    def enrich(self, rows):
        _, facts, _, _ = restrict(self.catalog, rows, DAY)
        data = dict(catalog=self.catalog, metrics=facts, titles={})
        base = Baseline(dict(version='previous'), self.path)
        base.cut = '2026-12-20'
        languages = lang.enrich_languages(data, self.reader, base, self.path)
        manifest = dict(version='test', start=DAY, end=DAY, coverage={'tiktok:2250': [DAY]},
                        generated_at=datetime.now(timezone.utc).isoformat(), iaa_coverage={'tiktok:2250': [DAY]},
                        database='snapshots/test.sqlite3', tiktok_effect_languages=languages)
        warehouse_refresh.snapshot(self.root, 'test', data, manifest)
        warehouse_refresh.atomic_json(self.root / 'current.json', manifest)
        return facts, base

    def report(self, actor=ADMIN, **filters):
        query = dict(start=[DAY], end=[DAY], platform=['tiktok'], group_by=['owner,language'])
        query.update(filters)
        return warehouse_reader.build_report(self.app, actor, query)

    def test_generic_reconciles_counts_deduplicates_payers_keeps_clicks_separate(self):
        for token in ('a', 'b', ''):
            self.bill(token, 'install')
        self.bill('a', 'install', t0=1)
        self.bill('a', 'af_purchase', 120000)
        self.bill('a', 'af_purchase', 180000)
        self.bill('b', 'af_purchase', 9900)
        self.bill('b', 'ad_revenue', 165, ts=STAMP-7200)
        self.bill('a', 'ad_revenue', 135)
        row = dict(effect('0001','None',3102,3,DAY), installs=3, conversions=2)
        (fact,), base = self.enrich([row])
        self.assertEqual(base.revised_tiktok, {fact_key(fact)})
        table = FACT_TABLES['tiktok']
        base.keys[table] = [fact_key(fact)]
        blocks, updates = base.partition(table, [('next', fact_key(fact), DAY)])
        self.assertEqual((list(blocks),len(updates)), ([],1))
        result = self.report()
        parts = {x['language']: x for x in result['rows'] if x['owner'] == UNASSIGNED}
        self.assertEqual(set(parts), {'','de','fr'})
        self.assertEqual((parts['de']['revenue_cents'],parts['de']['conversions']), (3001,1))
        self.assertEqual((parts['fr']['revenue_cents'],parts['fr']['installs']), (101,1))
        self.assertEqual((parts['']['clicks'],parts['']['views'],parts['']['installs']), (4,5,1))
        for key in lang.FIELDS:
            self.assertEqual(sum(r[key] for r in parts.values()), row[key])
        selected = self.report(language=['de'])
        self.assertEqual(selected['totals']['revenue_cents'], 3001)
        self.assertEqual(selected['quality']['unmatched_totals']['revenue_cents'], 3001)
        self.assertEqual(selected['trend'][0]['revenue_cents'], 3001)
        self.assertEqual(selected['ranking'][0]['language'], 'de')
        exported = list(csv.DictReader(io.StringIO(csv_export(selected).decode('utf-8-sig'))))
        self.assertEqual(exported[0]['语言'], 'de')

    def test_landing_and_campaign_never_transfer_owner(self):
        fresh = dict(effect('public','TTpost',450,25,DAY),tiktok_landing_drama='hu-id',tiktok_landing_source='Search')
        named = effect('', 'yingliang_post_CLV_VL_foo*1796644098noneja*Truncated', 500, 3, DAY)
        unrelated = effect('1','other*1796644098noneen*note',800,20,DAY)
        (a,b,c), _ = self.enrich([fresh,named,unrelated])
        self.assertNotIn('tiktok_language_parts',c)
        self.assertEqual(set(b['tiktok_language_parts']), {'ja'})
        result = self.report(group_by=['drama,language,owner'],drama=['hu-id'])
        row, = result['rows']
        self.assertEqual((row['owner'],row['language'],row['drama_label'],row['revenue_cents']),
                         (UNASSIGNED,'hu','Drama HU',450))
        self.assertEqual((row['published_count'],row['links']), (0,0))
        options = routes.build_options(self.app, ADMIN)['options']
        self.assertIn(dict(value='hu',label='hu'), options['language'])
        self.assertIn(dict(value='hu-id',label='Drama HU'), options['drama'])
        for actor in [dict(ADMIN,role='user',user_id='alice'),dict(ADMIN,tenant_key='elsewhere')]:
            self.assertEqual(self.report(actor)['totals']['revenue_cents'], 0)
            self.assertNotIn(UNASSIGNED,csv_export(self.report(actor)).decode('utf-8-sig'))
            self.assertNotIn('hu-id',str(routes.build_options(self.app,actor)['options']))

    def test_conflicts_and_late_exits_do_not_assign(self):
        self.drama.append(dict(id='de-id',language='en'))
        self.bill('a','install')
        self.bill('b','install',installed=STAMP-7000)
        self.bill('b','install',source='Featured')
        self.bill('c','install')
        self.bill('b','af_purchase',990000)
        row = dict(effect('0001','None',151,0,DAY),installs=4,conversions=0)
        (result,), _ = self.enrich([row])
        self.assertEqual(result['tiktok_language_parts'], {})
        self.assertEqual(self.report()['totals']['revenue_cents'],151)

    def test_failure_is_local_and_legacy_snapshot_remains_readable(self):
        self.reader.query.side_effect = RuntimeError('unavailable')
        (raw,named), _ = self.enrich([effect('0001','None',750,5,DAY),
                                      effect('123','yingliang_post_CLV_VL_user*1796644098nonees*abc',11,1,DAY)])
        self.assertNotIn('tiktok_language_parts',raw)
        self.assertEqual(self.report()['totals']['revenue_cents'],761)
        self.assertEqual(self.report(language=['es'])['totals']['revenue_cents'],11)
