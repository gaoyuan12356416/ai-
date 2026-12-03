import os
import re
import sqlite3
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.x_tag_publish import paid_metrics
from features.x_tag_publish.material_catalog import for_request, CatalogMetrics
from features.x_auto_posts.repositories import MetricTotals, MetricWindowSnapshot, MetricWindowRepository
from scripts.test_x_auto_post_selector import (
    FakeSource, FakeMetricStore, FakePublishedHistory, FakeStore, FakeValidator,
    drama, material, request, rules, selector,
)


class PaidQueryTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute("ATTACH ':memory:' AS fixture")
        self.db.execute("ATTACH ':memory:' AS ads_ai")
        self.db.execute('CREATE TABLE fixture.ads_custom_source_insight(product TEXT COLLATE NOCASE,platform INT,dt TEXT,data_source_id TEXT,resource_id TEXT,spend INT,af_revenue0 INT,data_source INT,source_type INT)')
        self.db.execute('CREATE TABLE ads_ai.cdreader_koc_drama(institution_user_id TEXT,project_type INT,is_show INT,story_id TEXT)')
        self.db.executemany('INSERT INTO ads_ai.cdreader_koc_drama VALUES(?,?,?,?)',[
            ('i',2,1,'1'),('i',2,1,'1'),('i',2,1,'2'),('i',2,0,'3'),('other',2,1,'4')])
        self.db.executemany('INSERT INTO fixture.ads_custom_source_insight VALUES(?,?,?,?,?,?,?,?,?)',[
            ('moboreels',0,'2026-12-02','1','10',10,2,6,3),
            ('MoboShort',0,'2026-12-02','1','20',40,8,6,3),
            ('moboreels',0,'2026-12-02','1','unknown',5,0,6,3),
            ('moboreels',0,'2026-12-02','2','21',0,0,6,3),
            ('Dramawave',0,'2026-12-02','1','10',9000,0,6,3),
            ('moboreels',1,'2026-12-02','1','10',8000,0,6,3),
            ('moboreels',0,'2026-12-01','1','10',7000,0,6,3),
            ('moboreels',0,'2026-12-02','3','30',6000,0,6,3),
            ('moboreels',0,'2026-12-02','4','40',5000,0,6,3),
            ('moboreels',0,'2026-12-02','1','10',4000,0,6,1),
            ('moboreels',0,'2026-12-02','1','10',3000,0,1,3),
        ])
        self.sql=[]
        def query(sql,args):
            self.assertNotIn('ads_drama_info',sql)
            self.assertNotIn('published_at',sql)
            self.assertEqual(sql.count('%s'),len(args))
            self.sql.append((sql,args))
            return [dict(row) for row in self.db.execute(re.sub(r' FORCE INDEX\(pss\)','',sql).replace('%s','?'),args)]
        self.source=SimpleNamespace(schema='fixture',mobo_products=('Moboreels','Moboshort'),mobo_ids={'1','2','3','4'},original=SimpleNamespace(_stream_select=query))

    @patch('features.moboreels_hit.institution_id',return_value='i')
    def test_join_scope_sum_products_and_missing_vs_measured_zero(self,_):
        result=paid_metrics.load(self.source,platform=0,metric_dates=['2026-12-02'],content_ids=['1','2','3','4'])
        self.assertEqual(result.drama('1').spend,Decimal(55))
        self.assertEqual(result.material('1','20').spend,Decimal(40))
        self.assertEqual(result.drama('2').spend,Decimal(0))
        self.assertIsNone(result.drama('3').spend)
        self.assertIsNone(result.drama('4').spend)
        self.assertIsNone(result.material('1','missing').spend)
        self.assertEqual(result.drama('1').d0_roas,Decimal(10)/55*100)
        self.source.mobo_products=('Moboreels',)
        self.assertEqual(paid_metrics.load(self.source,platform=0,metric_dates=['2026-12-02'],content_ids=['1']).drama('1').spend,15)

    def test_catalog_namespace_collision_is_independent(self):
        base=MetricWindowSnapshot(0,(),{'1':MetricTotals(Decimal(9000))},{('1','10'):MetricTotals(Decimal(8000))})
        mobo=paid_metrics.PaidWindow((),(),{'1':MetricTotals(Decimal(55))},{('1','10'):MetricTotals(Decimal(10))})
        window=paid_metrics.CatalogWindow(base,mobo)
        self.assertEqual(paid_metrics.totals(window,'dramawave','1').spend,9000)
        self.assertEqual(paid_metrics.totals(window,'moboreels','1').spend,55)
        self.assertEqual(paid_metrics.totals(window,'moboreels','1','10').spend,10)


class Source(FakeSource):
    schema='fixture';material_data_source=6
    def __init__(self):
        super().__init__([],{'10':[material('101','10',product='Moboreels')],
            '20':[material('201','20',product='Moboreels'),material('209','20',product='MoboShort')],
            '30':[material('301','30',product='Moboreels')]})
        self.effects=[dict(content_id='10',material_id='101',spend='20',af_revenue0='0'),
                      dict(content_id='20',material_id='201',spend='30',af_revenue0='0'),
                      dict(content_id='20',material_id='209',spend='80',af_revenue0='0')]
        self.failed=False
    def _stream_select(self,sql,args):
        if 'ads_custom_source_insight' in sql:
            if self.failed:raise OSError('paid metrics unavailable')
            return self.effects
        return [dict(story_id=cid,story_name='Story '+cid) for cid in ('10','20','30')]
    def list_material_rows(self,*,content_id,language,products=None):
        return self.materials.get(content_id,[])


@patch.dict(os.environ,{'MOBOREELS_INSTITUTION_USER_ID':'fixture'})
@patch('features.moboreels_library.settings.read_env_file',return_value={})
class PaidSelectionTests(unittest.TestCase):
    def setup_selector(self,profile=False):
        source=Source()
        class Validator(FakeValidator):
            def validate(self,mid):
                return dict(super().validate(mid),content_id={'101':'10','201':'20','209':'20','301':'30'}.get(mid,'DW'))
        base=selector(source,FakeMetricStore(ready_dates=[]),validator=Validator())
        if profile:
            from features.x_tag_publish.selection import ProfileSelector
            base=ProfileSelector(base.source,base.metrics,base.history,base.store,material_validator=base.material_validator)
        req=request(rules(material_products=['Moboreels','Moboshort'],drama={'resource_types':[]}))
        return source,base,req

    def test_real_paid_drama_then_material_rank_and_preview_has_no_reservation(self,_):
        source,base,req=self.setup_selector()
        result=for_request(base,req).preview(req)
        self.assertEqual(result.drama.content_id,'20')
        self.assertEqual(result.drama.metrics.spend,110)
        self.assertEqual(result.material.source.material_id,'209')
        self.assertEqual(result.material.metrics.spend,80)
        self.assertEqual(base.store.reserve_calls,[])
        source.materials['20']=[]
        self.assertEqual(for_request(base,req).preview(req).drama.content_id,'10')

    def test_missing_metrics_are_null_and_sort_after_real_zero(self,_):
        source,base,req=self.setup_selector()
        source.effects=[dict(content_id='20',material_id='209',spend='0',af_revenue0='0')]
        self.assertEqual(for_request(base,req).preview(req).material.source.material_id,'209')
        source.effects=[]
        result=for_request(base,req).preview(req).as_dict()
        self.assertIsNone(result['drama']['metrics']['spend'])
        self.assertIsNone(result['material']['metrics']['spend'])

    def test_paid_order_does_not_call_or_get_overridden_by_income_portrait(self,_):
        source,base,req=self.setup_selector(profile=True)
        with patch('features.x_tag_publish.selection.Decision',side_effect=AssertionError('portrait must not override paid order')):
            result=base.select_and_reserve(req)
        self.assertEqual(result.material.source.material_id,'209')
        self.assertEqual(result.reservation['tag_profile']['selection_mode'],'paid_metric_priority')
        self.assertFalse(result.reservation['tag_profile']['profile_applied'])

    def test_failed_paid_read_is_an_error_not_zero(self,_):
        source,base,req=self.setup_selector()
        source.failed=True
        with self.assertRaisesRegex(OSError,'paid metrics unavailable'):
            for_request(base,req).preview(req)

    def test_mixed_failure_preserves_healthy_namespace(self,_):
        source,base,req=self.setup_selector()
        source.failed=True
        adapted=for_request(base,req).source
        adapted.has_dramawave=True;adapted.dramawave_ids={'10'};adapted.mobo_ids={'10','20'}
        original=SimpleNamespace(load=lambda **kw:MetricWindowSnapshot(0,(),{'10':MetricTotals(Decimal(4))},{}))
        result=CatalogMetrics(original,adapted).load(platform=0,metric_dates=['2026-12-02'],content_ids=['10','20'])
        self.assertEqual(result.drama('10').spend,4)
        self.assertIsInstance(adapted.mobo_metric_error,OSError)
        self.assertIsNone(result.moboreels)


if __name__=='__main__':unittest.main()
