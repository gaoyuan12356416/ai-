from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from features.social_material_effects import data, daily, report, resources

NOW = datetime(2026, 11, 27, 4, tzinfo=timezone.utc)
ADMIN = dict(role='admin')


def post(pid='1', **changes):
    row = dict(post_id=pid,namespace='ads_custom_source',material_id='7',catalog='dramawave',
               material_name='Old material',content_id='drama1',drama_name='Drama',product='Dramawave',language='en',
               account_id='a',account_ids=['a'],published_at='2026-10-01T00:00:00Z',owner='u',tenant='t')
    row.update(changes)
    return row


class DailyReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def publish(self, day, posts, channel='facebook'):
        stamp = day+'T15:00:00+00:00'
        data.publish(self.root,channel,[dict(p,metrics_at=p.get('metrics_at',stamp)) for p in posts],
                     dict(version=stamp,generated_at=stamp,revenue_source_generated_at=stamp,revenue_through=day))

    def query(self, start='2026-11-25', end='2026-11-26', actor=None, **params):
        return report.query(dict(start=[start],end=[end],**{k:[str(v)] for k,v in params.items()}),
                            actor or ADMIN,self.root,now=NOW)

    def seed(self, channel='facebook'):
        self.publish('2026-11-24',[post(views=100,likes=10,comments=2,shares=1,reposts=1,quotes=0,bookmarks=3),
                                   post('2',views=20)],channel)
        self.publish('2026-11-25',[post(views=150,likes=15,comments=3,shares=3,reposts=2,quotes=1,bookmarks=4),
                                   post('2',views=None)],channel)
        income = dict(start='2026-11-24',end='2026-11-26',missing=[],daily={'2026-11-24':9999,'2026-11-25':100,'2026-11-26':250})
        self.publish('2026-11-26',[post(views=170,likes=18,comments=5,shares=4,reposts=3,quotes=1,bookmarks=6,
                                        revenue_cents=10349,_window_income=income),
                                   post('2',views=40,owner='v',_window_income=dict(income,missing=['2026-11-26'],daily={}))],channel)

    def test_group_and_filter_by_data_day_for_older_material(self):
        self.seed()
        result = self.query()
        self.assertEqual((result['total'],result['material_count'],result['data_days']),(2,1,2))
        self.assertEqual([p['data_date'] for p in result['items']],['2026-11-26','2026-11-25'])
        self.assertEqual([p['known']['views'] for p in result['items']],[20,50])
        self.assertEqual([p['known']['revenue_cents'] for p in result['items']],[250,100])
        self.assertEqual(result['summary']['views'],70)
        self.assertEqual(result['summary']['revenue_cents'],350)
        self.assertEqual(self.query(start='2026-11-25',end='2026-11-25')['summary']['views'],50)
        self.assertEqual(self.query(start='2026-11-26',end='2026-11-26')['summary']['views'],20)
        self.assertEqual(result['meta']['dates']['mode'],'daily_increment')

    def test_unknowns_are_not_zero_and_detail_matches_row(self):
        self.seed()
        row = self.query()['items'][0]
        self.assertIsNone(row['views'])
        self.assertEqual(row['coverage']['views'],1)
        self.assertEqual(row['post_count'],2)
        result = self.query(start='2026-11-26',view='posts',material_id='7')
        self.assertEqual(result['total'],2)
        self.assertEqual(result['summary']['views'],row['known']['views'])
        self.assertEqual(result['summary']['revenue_cents'],row['known']['revenue_cents'])
        self.assertIsNone(result['items'][1]['views'])
        self.assertIsNone(result['items'][1]['revenue_cents'])
        self.assertEqual(result['items'][0]['bookmarks'],2)
        self.assertNotIn('owner',result['items'][0])
        self.assertNotIn('account_ids',result['items'][0])

    def test_source_and_namespace_identity_and_non_date_filters(self):
        for channel in ('x','facebook'):
            self.seed(channel)
        result = self.query(start='2026-11-26')
        self.assertEqual((result['total'],result['material_count'],result['summary']['views']),(2,2,40))
        self.assertEqual(self.query(channel='x',q='old',language='en',product='Dramawave',account_id='a')['total'],2)
        self.assertEqual(self.query(channel='x',product='Other')['total'],0)
        self.publish('2026-11-26',[post(views=180),post('3',namespace='other',views=10,
                    published_at='2026-11-26T01:00:00Z')])
        self.assertEqual(self.query(start='2026-11-26',channel='facebook')['total'],2)

    def test_choose_dimensions_counts_coverage_and_pagination(self):
        self.seed()
        self.seed('x')
        (self.root / resources.FILENAME).write_text('{"dramawave":{"drama1":"0031"}}', encoding='utf-8')
        default = self.query()
        for group, total in [('date',2), ('drama',1), ('resource',1), ('channel',2), ('material',1),
                             ('date,channel',4), ('date,drama,resource,channel,material',4)]:
            result = self.query(group_by=group, page_size=1)
            self.assertEqual(result['total'],total)
            for field in ('summary','coverage','material_count','data_days','post_count'):
                self.assertEqual(result[field],default[field])
        resource = self.query(group_by='resource')['items'][0]
        self.assertEqual((resource['resource_id'],resource['account_count'],resource['post_count'],resource['post_days']),
                         ('0031',2,4,8))
        self.assertEqual((resource['views'],resource['known']['views'],resource['coverage']['views']),(None,140,4))
        self.assertEqual(self.query(group_by='channel',page=2,page_size=1)['items'][0]['channel'],'x')
        self.assertEqual(self.query(group_by='resource',q='absent')['total'],0)
        for invalid in ('unknown','date,date',''):
            with self.assertRaises(ValueError):
                self.query(group_by=invalid)

    def test_resource_unites_language_versions_and_preserves_unmatched(self):
        rows = [post(str(i),material_id=str(i),content_id=cid,catalog=catalog,views=i,
                     published_at='2026-11-26T00:00:00Z') for i,(cid,catalog) in enumerate(
                    [('en','dramawave'),('fr','dramawave'),('missing','dramawave'),('en','moboreels')],1)]
        self.publish('2026-11-26',rows)
        (self.root / resources.FILENAME).write_text(
            '{"dramawave":{"en":"03","fr":"03"},"moboreels":{"en":"03"}}', encoding='utf-8')
        groups = {(r['catalog'],r['resource_id']):r for r in self.query(group_by='resource')['items']}
        self.assertEqual({k:v['views'] for k,v in groups.items()},
                         {('dramawave','03'):3,('dramawave',''):3,('moboreels','03'):4})
        self.assertEqual(self.query(group_by='drama')['total'],4)
        self.assertEqual(self.query(view='posts',catalog='dramawave',resource_id='03')['total'],2)
        self.assertEqual(self.query(view='posts',resource_missing='1')['total'],1)

    def test_resource_lookup_rejects_conflicts_and_case_mismatches(self):
        reader = Mock()
        reader.query.return_value = [dict(id=cid,code=code) for cid,code in (
            ('A','008'),('A','008'),('B','R1'),('B','R2'),('C','0'),('a','009'))]
        self.assertEqual(resources.resolve('dramawave',['A','B','C'],reader),{'A':'008'})

    def test_english_titles_follow_drama_without_splitting_groups(self):
        mapping = {'dramawave': {'es':'03', 'id':'03', 'en':'04', 'fr':'04', 'other':'05'},
                   'moboreels': {'es':'03'}}
        rows = [post(str(i), content_id=cid, catalog=cat, views=i, published_at='2026-11-26T00:00:00Z')
                for i,(cat,cid) in enumerate(((cat,cid) for cat in mapping for cid in mapping[cat]), 1)]
        self.publish('2026-11-26', rows)
        groups = 'date,drama,channel,material'
        before = self.query(group_by=groups)
        self.assertEqual({r['drama_english_status'] for r in before['items']}, {'unavailable'})
        reader = Mock()
        reader.query.side_effect = [
            [dict(id='a',code='03',name='Shared'), dict(id='b',code='03',name='Shared (Dubbed)'),
             dict(id='en',code='04',name='First'), dict(id='EN',code='04',name='Second')],
            [dict(id='a',code='03',name='Other product')]]
        resources.refresh_english(self.root, mapping, reader)
        self.assertIn("app_id=1479 AND language='en'", reader.query.call_args_list[0].args[0][0])
        self.assertIn("app_id=2373 AND language='en'", reader.query.call_args_list[1].args[0][0])
        after = self.query(group_by=groups)
        found = {(r['catalog'],r['content_id']):(r['drama_english_name'], r['drama_english_status'])
                 for r in after['items']}
        self.assertEqual(found, {
            ('dramawave','es'):('Shared','matched'), ('dramawave','id'):('Shared','matched'),
            ('dramawave','en'):('First','matched'), ('dramawave','fr'):('','ambiguous'),
            ('dramawave','other'):('','missing'), ('moboreels','es'):('Other product','matched')})
        for field in ('total','summary','coverage','post_count','group_by'):
            self.assertEqual(before[field], after[field])
        self.assertNotIn('drama_english_name', self.query(group_by='channel')['items'][0])

    def test_failed_title_read_preserves_last_good_product_and_refreshes_others(self):
        resources.save(self.root / resources.TITLE_FILE.format('dramawave'), {'drama1':'Last good'})
        reader = Mock()
        reader.query.side_effect = [TimeoutError(), [dict(id='other',code='02',name='Fresh')]]
        mapping = {'dramawave': {'drama1':'01'}, 'moboreels': {'other':'02'}}
        with patch('builtins.print') as log:
            resources.refresh_english(self.root, mapping, reader)
        self.assertIn('english_titles_refresh_failed', log.call_args.args[0])
        rows = [post(), post('2',catalog='moboreels',content_id='other')]
        resources.add_english_titles(rows, self.root)
        self.assertEqual([r['drama_english_name'] for r in rows], ['Last good','Fresh'])

    def test_beijing_midnight_new_posts_and_utc_income(self):
        income = dict(start='2026-11-25',end='2026-11-26',missing=[],daily={'2026-11-25':30,'2026-11-26':40})
        self.publish('2026-11-26',[post(published_at='2026-11-25T16:00:00Z',views=5,_window_income=income)])
        rows = self.query()['items']
        self.assertEqual((rows[0]['data_date'],rows[0]['views'],rows[0]['revenue_cents']),('2026-11-26',5,40))
        self.assertEqual((rows[1]['data_date'],rows[1]['views'],rows[1]['revenue_cents']),('2026-11-25',None,30))
        self.assertEqual(self.query()['meta']['dates']['revenue_timezone'],'UTC')

    def test_missing_endpoint_reset_and_stale_field_never_use_lifetime(self):
        self.publish('2026-11-25',[post(views=200,likes=30),post('2',material_id='8',views=40)])
        self.publish('2026-11-26',[post(views=100,likes=30,_metric_times={'likes':'2026-11-25T15:00:00Z'}),
                                   post('2',material_id='8',views=40,metrics_at='2026-11-25T15:00:00Z'),
                                   post('3',material_id='9',views=900)])
        rows = {r['material_id']:r for r in self.query(start='2026-11-26')['items']}
        self.assertIsNone(rows['7']['views'])
        self.assertIsNone(rows['7']['likes'])
        self.assertIsNone(rows['9']['views'])
        self.assertNotIn('8',rows)  # No evidence on the selected data date.

    def test_permissions_are_preserved_for_post_details(self):
        self.seed()
        self.seed('x')
        actor = dict(role='user',user_id='u',tenant_key='t')
        self.assertEqual(self.query(start='2026-11-26',actor=actor,channel='facebook',view='posts')['total'],1)
        self.assertEqual(self.query(start='2026-11-26',actor=dict(actor,tenant_key='other'),channel='facebook',view='posts')['total'],0)
        with patch.object(report,'visible_x',return_value=['a']):
            self.assertEqual(self.query(start='2026-11-26',actor=actor,channel='x',view='posts')['total'],2)
        with patch.object(report,'visible_x',return_value=[]):
            self.assertEqual(self.query(start='2026-11-26',actor=actor,channel='x',view='posts')['total'],0)

    def test_sort_pagination_empty_range_and_default_dates(self):
        self.seed()
        asc = self.query(sort='data_date',direction='asc',page_size=1)
        self.assertEqual((asc['total'],asc['items'][0]['data_date']),(2,'2026-11-25'))
        self.assertEqual(self.query(sort='views',page_size=1)['items'][0]['data_date'],'2026-11-25')
        beyond = self.query(page=3,page_size=1)
        self.assertEqual((beyond['total'],beyond['items'],beyond['summary']['views']),(2,[],70))
        empty = self.query(start='2026-10-01',end='2026-10-02')
        self.assertEqual((empty['total'],empty['items'],empty['summary']['views']),(0,[],None))
        self.assertEqual(daily.date_range(now=NOW),('2026-11-20','2026-11-26','2026-11-27'))
        self.assertEqual(daily.date_range(now=datetime(2026,11,26,16,tzinfo=timezone.utc))[1],'2026-11-26')
        self.assertTrue(self.query(start='2026-11-27',end='2026-11-27')['meta']['dates']['includes_today'])
        for params in (dict(start='bad'),dict(start='2026-11-27',end='2026-11-26'),dict(sort='published_at')):
            with self.assertRaises(ValueError): self.query(**params)

    def test_old_snapshot_is_unavailable_and_other_channel_continues(self):
        self.seed()
        self.seed('x')
        with closing(sqlite3.connect(self.root/'x.sqlite3')) as db:
            for name in ('counter_day','income_day','income_scope'):
                db.execute('DROP TABLE '+name)
            db.commit()
        result = self.query(start='2026-11-26')
        self.assertFalse(result['meta']['dates']['availability']['x']['available'])
        self.assertEqual((result['total'],result['summary']['views']),(1,20))

    def test_retention_does_not_turn_pruned_income_into_zero(self):
        self.publish('2026-11-26',[post(_window_income=dict(start='2026-10-01',end='2026-11-26',missing=[],
                                    daily={'2026-10-01':9000,'2026-11-26':100}))])
        old = self.query(start='2026-10-01',end='2026-10-01')
        self.assertEqual(old['total'],0)
        self.assertIsNone(old['summary']['revenue_cents'])
        current = self.query(start='2026-11-26')
        self.assertEqual(current['summary']['revenue_cents'],100)


if __name__ == '__main__':
    unittest.main()
