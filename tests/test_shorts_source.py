"""Offline SQL projections and video metadata for the Shorts selector."""
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from features.youtube_auto_publish import shorts_source as src
from features.youtube_auto_publish import shorts_metrics as metrics


class Selection(unittest.TestCase):
    def setUp(self):
        self.queries = []
        self.catalog = [dict(content_id=cid, language='en', drama_name='Title', type=1,
                             series_code=str(100+i), deploy_time=1700000000)
                        for i,cid in enumerate(('example101','example102'))]
        self.items = [dict(material_id=str(i), language='en', content_id=cid, source_duration_seconds=490,
                           product='Dramawave' if i==1 else 'Drama-社媒专用素材',
                           source_url=f'http://{src.COS}/{i}.mp4')
                      for i,cid in enumerate(('example101','example101','example102'),1)]
        self.banned = []
        self.source = src.ShortSource(self.query)
        def metadata(rows):
            for r in rows:
                r.update(drama_status='matched', macro_name='Localized', macro_desc='Story')
        self.source.metadata = metadata
        ads = patch.object(metrics,'advertising',return_value=(
            {'example101':metrics.values(150,60),'example102':metrics.values(100,23)},
            {('example101','1'):metrics.values(50,40),('example101','2'):metrics.values(100,20)}))
        self.ads=ads.start()
        self.addCleanup(ads.stop)

    def query(self, sql):
        self.queries.append(sql)
        if 'blacklist' in sql:
            data=self.banned
        elif 'ads_drama_info' in sql:
            data=self.catalog
        else:
            self.assertIn("s.product IN ('Dramawave','Drama-社媒专用素材')", sql)
            data=self.items
        return [(json.dumps(row).encode().hex(),) for row in data]

    def ids(self, config=None, profile=None, **options):
        rows=list(self.source.candidates(config or {},'en',options,profile))
        for row in rows:
            self.assertTrue(row['source_url'].startswith('https://'))
            self.assertEqual(row['description'],'Story')
        return [row['material_id'] for row in rows]

    def test_modes_and_defaults(self):
        self.assertEqual(self.ids(),['1','2','3'])
        self.assertEqual(self.ids(mode='material',material_id='2'),['2'])
        self.assertEqual(self.ids(mode='drama',resource_ids=['101']),['3'])
        self.assertEqual(self.ids(mode='pool',material_ids=['3','2']),['3','2'])
        self.assertEqual(self.ids(mode='serial',content_id='example101',material_ids=['2','1','3']),['2','1'])
        self.ads.assert_called_once()

    def test_selection_guards(self):
        self.banned=[dict(type=0,id='101')]
        self.items[1]['language']='es'
        self.items.append(dict(self.items[0],material_id='4',source_url='https://invalid.test/video'))
        self.assertEqual(self.ids(),['1'])
        with self.assertRaises(src.WorkflowError):
            self.ids(mode='material',material_id='1 OR 1')
        self.assertEqual(src._bounds(src.launch_window('-1~0'),500000),(500000,586400))

    def test_youtube_visits_and_thresholds(self):
        config=dict(material_rule=dict(effect_channel='youtube',sort_by='x_visits',x_visits_min=5))
        with patch.object(metrics,'youtube',return_value={('example101','2'):dict(x_visits=22)}):
            self.assertEqual(self.ids(config),['2'])
        for rule in [dict(roas_min=10,roas_max=3),dict(effect_channel='youtube',sort_by='x_views'),
                     dict(duration_min_seconds=3601),dict(x_views_min=float('nan'))]:
            with self.assertRaises(src.WorkflowError):
                self.ids(dict(material_rule=rule))
        self.assertEqual(self.ids(dict(material_rule=dict(roas_min=35))),['1'])

    def test_profile(self):
        self.source.cache['tags']={('example101','en'):{},('example102','en'):dict(audience='f',themes=['love'])}
        profile=dict(audiences=[dict(key='f',share_bp=5000,matchable=True,
                                      children=[dict(key='love',share_bp=5000,matchable=True)])])
        self.assertEqual(self.ids(profile=profile),['3','1','2'])
        self.assertEqual(self.ids(dict(model='rules'),profile=profile),['1','2','3'])

    def test_pool_never_expands_to_the_catalogue(self):
        cfg = dict(model='pool')
        self.assertEqual(self.ids(cfg), [])
        self.assertEqual(self.ids(cfg, mode='template', material_ids=[]), [])
        self.assertEqual(self.ids(cfg, mode='profile_pool', material_ids=[]), [])
        with self.assertRaises(src.WorkflowError):
            self.ids(cfg, mode='profile_pool', material_ids=list(range(1,501))+['bad'])
        self.assertFalse(self.queries)
        self.ads.assert_not_called()
        self.assertEqual(self.ids(cfg, mode='template', material_ids=['2']), ['2'])
        self.assertEqual(self.ids(cfg, mode='profile_pool', material_ids=['9']), [])
        self.assertEqual(self.ids(cfg, mode='pool', material_ids=['3','2']), ['3','2'])
        self.assertEqual(self.ids(cfg, mode='material', material_id='1'), ['1'])
        self.assertEqual(self.ids(cfg, mode='serial', content_id='example101',material_ids=['2','1']), ['2','1'])

    def test_pool_profiles_rank_globally_then_apply_rules_and_reuse_reads(self):
        cfg = dict(model='pool')
        mids = ['2','1',*map(str,range(4,502)),'3','2']
        opts = dict(mode='profile_pool',material_ids=mids)
        self.source.cache['tags'] = {}
        def profile(theme):
            return dict(audiences=[dict(key='f',matchable=True,children=[
                dict(key=theme,channel_share_bp=6000,matchable=True)])])
        tags = {('example101','en'):dict(audience='f',themes=['action']),
                ('example102','en'):dict(audience='f',themes=['love'])}
        with patch.object(src,'classifications',return_value=tags) as classify:
            self.assertEqual(self.ids(cfg,profile('love'),**opts), ['3','1','2'])
            reads = len(self.queries)
            self.assertEqual(self.ids(cfg,profile('action'),**opts), ['1','2','3'])
            self.assertEqual(self.ids(cfg,**opts), ['1','2','3'])
            asc = dict(cfg,material_rule=dict(sort_direction='asc'))
            self.assertEqual(self.ids(asc,**opts), ['2','1','3'])
            self.assertEqual(self.ids(cfg,profile('love'),material_ids=['1','9']), ['1'])
            self.assertEqual(len(self.queries), reads)
            self.ads.assert_called_once()
            classify.assert_called_once()
            self.assertCountEqual(classify.call_args.args[0], list(tags))
        media = [sql for sql in self.queries if 'ads_custom_source' in sql]
        self.assertEqual(len(media), 2)
        self.assertTrue(all('FORCE INDEX(PRIMARY)' in sql for sql in media))
        self.assertIn('s.id IN (3)', media[-1])

    def test_pool_enriches_only_requested_pages_and_bounds_each_lookup(self):
        self.catalog = [dict(self.catalog[0],content_id=f'example{i:04}') for i in range(501)]
        self.items = [dict(self.items[0],material_id=str(i),content_id=r['content_id'])
                      for i,r in enumerate(self.catalog,1)]
        cfg = dict(model='pool')
        opts = dict(mode='profile_pool',material_ids=list(range(1,502)))
        with patch.object(self.source,'metadata',wraps=self.source.metadata) as resolve:
            stream = self.source.candidates(cfg,'en',opts)
            self.assertEqual(next(stream)['material_id'],'1')
            resolve.assert_called_once()
            self.assertEqual(len(resolve.call_args.args[0]),20)
            self.assertEqual(len(list(stream)),500)
            self.assertEqual(resolve.call_count,26)
            self.assertEqual(len(self.ids(cfg,**opts)),501)
            self.assertEqual(resolve.call_count,26)
        for table,column in [('ads_custom_source','s.id'),('ads_drama_info','i.content_id')]:
            batches = [sql.split(column+' IN (')[1].split(')')[0].split(',')
                       for sql in self.queries if table in sql]
            self.assertEqual(list(map(len,batches)), [500,1])

    def test_pool_still_requires_language_url_blacklist_metrics_and_cover(self):
        self.banned = [dict(type=1,id='example102')]
        self.items.append(dict(self.items[0],material_id='4',language='es'))
        self.items.append(dict(self.items[0],material_id='5',source_url='https://example.org/5'))
        cfg = dict(model='pool')
        opts = dict(mode='profile_pool',material_ids=['3','2','4','5','1'])
        self.assertEqual(self.ids(cfg,**opts), ['1','2'])
        self.assertEqual(self.ids(dict(cfg,drama_rule=dict(resource_type_v2=['9'])),**opts), [])
        self.assertEqual(self.ids(dict(cfg,material_rule=dict(roas_min=35)),**opts), ['1'])
        self.assertEqual(self.ids(dict(cfg,cover_mode='review'),**opts), [])

    def test_pool_label_timeout_preserves_cached_and_later_matches(self):
        profile = dict(audiences=[dict(key='f',matchable=True,children=[
            dict(key='love',share_bp=8000,matchable=True)],share_bp=5000)])
        tag = dict(audience='f',themes=['love'])
        self.source.cache['tags'] = {('cached','en'):tag}
        rows = ['cached',*map(str,range(21))]
        taxonomy = SimpleNamespace(classification_index=lambda source,unused,ids:{(ids[0],'en'):tag})
        modules = {'features.x_tag_revenue.taxonomy':taxonomy,
                   'features.x_tag_revenue.core':SimpleNamespace(language=str)}
        error = src.WorkflowError('timeout','timeout',503)
        with patch.dict(sys.modules,modules), patch.object(src,'classifications',side_effect=TimeoutError), \
             patch.object(self.source,'_rows',side_effect=[error,[]]) as read:
            score = self.source._score_profile('en',rows,profile,inventory=True)
            self.assertEqual((score['cached'],score['0'],score['20']), (4000,0,4000))
            self.assertEqual(self.source._score_profile('en',rows,profile,inventory=True),score)
            self.assertEqual(read.call_count,2)

    @patch.object(src.subprocess,'run')
    def test_portrait(self, run):
        src._portrait.cache_clear()
        self.addCleanup(src._portrait.cache_clear)
        self.assertFalse(self.source.portrait(dict(source_url='file:///tmp/not-a-video')))
        run.assert_not_called()
        for i,(w,h,turn,target) in enumerate([(720,1280,0,True),(1080,1080,0,True),
                                                (1920,1080,0,False),(1920,1080,90,True)]):
            run.return_value.stdout=json.dumps(dict(streams=[dict(width=w,height=h,
                                                 side_data_list=[dict(rotation=turn)])]))
            row=dict(source_url=f'https://{src.COS}/{i}.mp4')
            self.assertEqual(self.source.portrait(row),target)
            self.assertEqual(self.source.portrait(row),target)
        self.assertEqual(run.call_count,4)


class Metrics(unittest.TestCase):
    def test_ready_days_only(self):
        with TemporaryDirectory() as root:
            path=Path(root)/'ad.db'
            db=sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE tt_auto_metric_active_pointer(generation_id,platform,product,metric_date);
                CREATE TABLE tt_auto_metric_generation(id,platform,product,metric_date,status);
                CREATE TABLE tt_auto_metric_daily(generation_id,content_id,material_id,spend,af_revenue0);
                INSERT INTO tt_auto_metric_active_pointer VALUES(1,0,'Dramawave','2026-12-01');
                INSERT INTO tt_auto_metric_generation VALUES(1,0,'Dramawave','2026-12-01','ready');
                INSERT INTO tt_auto_metric_daily VALUES(1,'a','2',200,120),(2,'a','2',30,10);
            """)
            db.close()
            drama,material=metrics.advertising('2026-12-01','2026-12-01',path)
            self.assertEqual(drama['a']['roas'],60)
            self.assertEqual(material['a','2']['spend'],200)
            with self.assertRaises(src.WorkflowError):
                metrics.advertising('2026-12-01','2026-12-02',path)
