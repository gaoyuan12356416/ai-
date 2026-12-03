import copy
from datetime import datetime, timezone
from decimal import Decimal
import unittest
from unittest.mock import patch

from tests.test_fb_mobo_launch_window import MoboLaunchWindowTests
from features.fb_auto_posts import mobo_paid_metrics as paid
from features.fb_auto_posts.repositories import RepositoryError


class PaidMetricsTests(unittest.TestCase):
    def setUp(self):
        self.f = MoboLaunchWindowTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.cfg = dict(self.f.config, metric_window_days=7, metric_platform=0,
                        drama_launch_window_days=0, drama_rule=dict(sort_by='spend', sort_direction='desc'),
                        material_rule=dict(self.f.config['material_rule'], sort_by='spend', sort_direction='desc'))
        self.dates = paid.dates_for(self.cfg, self.f.repo.now_fn())

    def effect(self, cid, mid, spend, *, product='Moboreels', dt=None, platform=0, source=6, kind=3, revenue=0):
        self.f.db.execute('INSERT INTO ads_custom_source_insight VALUES (?,?,?,?,?,?,?,?,?)',
                          (product,platform,dt or self.dates[-1],source,kind,str(cid),str(mid),spend,revenue))

    def snapshot(self, cfg=None):
        with patch('features.fb_video_publish.moboreels.institution_id', return_value='scope'):
            return self.f.repo.candidate_snapshot(cfg or self.cfg)

    def test_join_both_products_all_story_materials_and_thresholds(self):
        self.f.story(1,self.f.now);self.f.story(2,self.f.now);self.f.story(3,self.f.now)
        self.f.db.execute("UPDATE ads_custom_source SET data_source_id='101' WHERE id=3")
        self.effect(101,1,600);self.effect(101,1,400,product='MoboShort',dt=self.dates[0])
        self.effect(101,3,2000);self.effect(101,99,3000)  # Outside eligible source material set, still drama spend.
        self.effect(102,2,5000)
        for kwargs in ({'product':'Dramawave'},{'dt':'2000-01-01'},{'platform':1},{'source':5},{'kind':2}):
            self.effect(101,1,99999,**kwargs)
        cfg=copy.deepcopy(self.cfg);cfg['drama_rule']['spend_min']='5000';cfg['material_rule']['spend_min']='1000'
        rows=self.snapshot(cfg)
        self.assertEqual(rows.metric_dates,self.dates)
        self.assertEqual([(r.content_id,r.material_id,r.drama_spend,r.material_spend) for r in rows.candidates],
                         [('101','3',Decimal(6000),Decimal(2000)),('101','1',Decimal(6000),Decimal(1000)),('102','2',Decimal(5000),Decimal(5000))])
        cfg['material_products']=['Moboreels']
        self.assertEqual([r.material_id for r in self.snapshot(cfg).candidates],['3','2'])

    def test_missing_zero_and_roas_ranges(self):
        self.f.story(1,self.f.now);self.f.story(2,self.f.now);self.f.story(3,self.f.now)
        self.effect(102,2,0);self.effect(103,3,100,revenue=50)
        rows=self.snapshot().candidates
        self.assertEqual([r.material_id for r in rows],['3','2','1'])
        self.assertIsNone(rows[-1].material_spend)
        self.assertEqual(rows[1].material_spend,Decimal(0))
        cfg=copy.deepcopy(self.cfg);cfg['material_rule']['roas_min']='50'
        self.assertEqual([r.material_id for r in self.snapshot(cfg).candidates],['3'])

    def test_membership_exists_does_not_multiply_and_requires_visible_institution(self):
        self.f.story(1,self.f.now)
        self.effect(101,1,100)
        self.f.db.execute("INSERT INTO ads_ai.cdreader_koc_drama SELECT * FROM ads_ai.cdreader_koc_drama")
        _,dramas,_=paid.load(self.f.repo.mysql,self.cfg,['101'],self.f.repo.now_fn(),'scope')
        self.assertEqual(dramas['101'][0],Decimal(100))
        self.f.db.execute("UPDATE ads_ai.cdreader_koc_drama SET institution_user_id='other'")
        self.assertEqual(paid.load(self.f.repo.mysql,self.cfg,['101'],self.f.repo.now_fn(),'scope')[1],{})
        self.f.db.execute("UPDATE ads_ai.cdreader_koc_drama SET institution_user_id='scope',is_show=0")
        self.assertEqual(paid.load(self.f.repo.mysql,self.cfg,['101'],self.f.repo.now_fn(),'scope')[1],{})

    def test_paid_batch_reads_provider_portraits_and_exact_language_before_page_allocation(self):
        self.f.story(1,self.f.now);self.f.story(2,self.f.now)
        self.effect(101,1,9000);self.effect(102,2,7000)
        self.f.db.execute("UPDATE ads_ai.cdreader_koc_drama SET channel_text='女频',c_name='萌宝'")
        cfg = dict(self.cfg, _profile_selection=True, _candidate_limit=1)
        snap = self.snapshot(cfg)
        self.assertEqual([x.material_id for x in snap.candidates], ['1','2'])
        self.assertEqual(snap.profile_classifications[('102','en')]['audience'], 'female')
        self.assertIn('family',snap.profile_classifications[('102','en')]['themes'])
        self.f.db.execute("UPDATE ads_ai.cdreader_koc_drama SET lang_id=16 WHERE story_id='101'")
        self.assertEqual([x.material_id for x in self.snapshot(cfg).candidates], ['2'])
        self.assertFalse(paid.priority(dict(self.cfg,hit_drama_publish={'content_ids':['101']})))
        self.assertFalse(paid.priority(dict(self.cfg,hit_material_publish={'material_id':'3'})))
        self.assertFalse(paid.requested(dict(self.cfg,hit_drama_publish={'content_ids':['101']})))
        self.assertFalse(paid.priority(dict(self.cfg,material_products=['Dramawave'])))

    def test_failed_metric_read_propagates(self):
        self.f.story(1,self.f.now)
        select=self.f.repo.mysql.select
        def broken(sql,params):
            if 'ads_custom_source_insight' in sql:
                raise RepositoryError('fb_auto_source_query_failed','read failed',503)
            return select(sql,params)
        with patch.object(self.f.repo.mysql,'select',side_effect=broken):
            with self.assertRaises(RepositoryError):self.snapshot()

    def test_beijing_complete_days(self):
        self.assertEqual(paid.dates_for({'metric_window_days':1},datetime(2026,12,2,16,0,tzinfo=timezone.utc)),('2026-12-02',))


if __name__=='__main__':unittest.main()
