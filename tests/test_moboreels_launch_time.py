"""Social-only past windows for tag and legacy X, and explicit Beijing boundaries."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features import moboreels_launch_time as launch


class ClockTests(unittest.TestCase):
    def test_beijing_midnight_and_invalid_times(self):
        self.assertEqual(launch.parse('2026-12-03 00:00:00'),
                         int(datetime(2026,12,2,16,tzinfo=timezone.utc).timestamp()))
        for raw in ('',None,'2026-02-30 12:00:00','2026-12-03 99:00:00','2026-12-03'):
            self.assertEqual(launch.parse(raw),0)
        now=launch.parse('2026-12-03 00:00:00')
        self.assertFalse(launch.matches('2026-11-26 00:00:00',7,now))
        self.assertTrue(launch.matches('2026-11-26 00:00:00','0~7',now))
        self.assertTrue(launch.matches('',0,now))
        self.assertTrue(launch.matches('2026-12-04 00:00:00','-1~0',now))


class TagPastWindowTests(unittest.TestCase):
    @patch.dict(os.environ, {'MOBOREELS_INSTITUTION_USER_ID':'test-institution'})
    @patch('features.moboreels_library.settings.read_env_file', return_value={})
    def test_7_day_window_selects_social_catalog_without_product_lookup(self, _env):
        from features.x_tag_publish.material_catalog import for_request
        from scripts import test_tag_mobo_catalog as fixtures
        from scripts.test_x_auto_post_selector import FakeMetricStore, request, rules
        fixture=fixtures.MoboTests()
        source=fixture.source()
        req=request(rules(material_products=['Moboreels','Moboshort'],drama={'resource_types':[], 'launch_window_days':7}))
        at=int((req.now-timedelta(days=2)).timestamp())
        original_select=source._stream_select
        def query(sql,params):
            self.assertNotIn('ads_drama_info',sql)
            self.assertEqual(sql.count('%s'),len(params))
            return [dict(row,source_publish_time=launch.text_at(at)) for row in original_select(sql,params)]
        source._stream_select=query
        base=fixture.selector(source,FakeMetricStore(ready_dates=[]))
        result=for_request(base,req).preview(req)
        self.assertEqual(result.drama.catalog,'moboreels')
        self.assertEqual(result.drama.deploy_time,at)
        self.assertEqual(result.material.source.material_id,'20')
        self.assertIsNone(source.drama_call)
        from features.x_auto_posts.selector import NoEligibleMaterial
        at=int((req.now-timedelta(days=8)).timestamp())
        with self.assertRaises(NoEligibleMaterial):
            for_request(base,req).preview(req)
        at=0
        with self.assertRaises(NoEligibleMaterial):
            for_request(base,req).preview(req)
        # Explicit hit publishing clears the saved window after catalog adaptation.
        adapted=for_request(base,req)
        hit=replace(req,rules=replace(req.rules,drama=replace(req.rules.drama,launch_window_days=0)))
        self.assertEqual(adapted.preview(hit).drama.deploy_time,0)


class LegacyPastWindowTests(unittest.TestCase):
    @patch.dict(os.environ, {'MOBOREELS_INSTITUTION_USER_ID':'test-institution'})
    @patch('features.moboreels_library.settings.read_env_file', return_value={})
    def test_legacy_adapter_uses_social_timestamp_and_preserves_zero(self, _env):
        from features.x_posts import moboreels_auto
        from features.x_auto_posts import repositories
        now=launch.parse('2026-12-03 12:00:00')
        rows=[dict(story_id=str(i),story_name='story',source_publish_time=value) for i,value in enumerate(
              ['2026-12-01 12:00:00','2026-11-25 12:00:00','','2026-12-04 12:00:00'],1)]
        def query(sql,params):
            self.assertNotIn('ads_drama_info',sql)
            self.assertEqual(sql.count('%s'),len(params))
            return rows
        base=SimpleNamespace(schema='source',material_data_source=6,app_id=1479,_stream_select=query)
        adapter=moboreels_auto.Source(base,repositories)
        selected=adapter.list_drama_rows(language='en',now_epoch=now,deploy_since_epoch=now-7*86400)
        self.assertEqual([row.content_id for row in selected],['1'])
        self.assertEqual(selected[0].deploy_time,launch.parse('2026-12-01 12:00:00'))
        self.assertEqual(len(adapter.list_drama_rows(language='en',now_epoch=now)),4)
        metric=SimpleNamespace(minimum=None,maximum=None)
        moboreels_auto.validate_rules(SimpleNamespace(
            drama=SimpleNamespace(resource_types=[],launch_window_days=7,spend=metric,d0_roas=metric),
            material=SimpleNamespace(spend=metric,d0_roas=metric)))
