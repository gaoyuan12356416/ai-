"""UTC income lag must defer selection, never create all-skipped runs."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import tempfile
import unittest

from features.social_material_effects import data, selection
from features.fb_auto_posts.core import ActorScope, FBAutoPostStore
from features.fb_auto_posts.repositories import CandidateSnapshot, MaterialCandidate, PageTarget, RepositoryError
from features.fb_auto_posts.service import Runtime
from scripts.test_fb_auto_validation import payload


class ReadinessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, SOCIAL_MATERIAL_EFFECT_ROOT=str(self.root))
        env.start(); self.addCleanup(env.stop)
        self.now = datetime(2026,12,7,17,tzinfo=timezone.utc)
        self.cfg = dict(product='Dramawave', metric_window_days=3, drama_rule={},
                        material_rule=dict(effect_channel='facebook', x_revenue_min='100',
                                           sort_by='x_revenue', sort_direction='desc'))

    def publish(self, through, cents=20000, missing=(), source='facebook'):
        stamp = self.now.isoformat()
        post = dict(post_id='1',namespace='ads_custom_source',material_id='7',catalog='dramawave',
                    content_id='story',product='Dramawave',language='en',account_id='11',
                    published_at='2026-12-01T00:00:00Z',
                    _window_income=dict(start='2026-12-01',end=through,missing=list(missing),
                                        daily={'2026-12-05':cents}))
        data.publish(self.root,source,[post],dict(version=stamp,generated_at=stamp,revenue_through=through))

    def test_missing_day_defers_then_new_snapshot_selects_without_threshold_change(self):
        self.publish('2026-12-06')
        for call in (lambda: selection.facebook_rules(self.cfg,'en',now=self.now),
                     lambda: selection.pin_facebook_config(self.cfg,['en'],self.now)):
            with self.assertRaises(RepositoryError) as caught: call()
            self.assertEqual(caught.exception.code,'fb_social_revenue_window_not_ready')
            self.assertIn('2026-12-07',str(caught.exception))
        self.now += timedelta(hours=8)
        self.publish('2026-12-07')
        cfg = selection.pin_facebook_config(self.cfg,['en'],self.now)
        rule = selection.facebook_rules(cfg,'en',now=self.now)
        self.assertTrue(rule.matches('material','story','7'))
        self.assertEqual(rule.audit('story','7')['material']['facts']['known']['revenue_cents'],20000)
        self.assertEqual(rule.dates,('2026-12-05','2026-12-07'))
        self.assertEqual(self.cfg['material_rule']['x_revenue_min'],'100')

    def test_sort_only_and_report_reads_are_unaffected(self):
        self.publish('2026-12-06')
        cfg = dict(self.cfg,material_rule=dict(sort_by='x_revenue',sort_direction='desc'))
        self.assertIs(selection.pin_facebook_config(cfg,['en'],self.now),cfg)
        rule = selection.facebook_rules(cfg,'en',now=self.now)
        self.assertTrue(rule.matches('material','story','7'))
        self.assertEqual(rule.rank('material','story','7'),(True,0))
        selection.load('material','facebook','en',['Dramawave'],dates=('2026-12-05','2026-12-07'))

    def test_ready_zero_and_single_post_gap_stay_ineligible(self):
        for cents,missing in [(0,()),(20000,('2026-12-06',))]:
            self.publish('2026-12-07',cents,missing)
            rule = selection.facebook_rules(self.cfg,'en',now=self.now)
            self.assertFalse(rule.matches('material','story','7'))

    def test_upper_bound_and_revenue_percentile_also_wait(self):
        self.publish('2026-12-06')
        for change in [dict(x_revenue_max=100),dict(social_top_percent=dict(metric='revenue',percent=10))]:
            cfg = dict(self.cfg,material_rule=dict(sort_by='spend',sort_direction='desc',**change))
            with self.assertRaises(RepositoryError): selection.facebook_rules(cfg,'en',now=self.now)

    def test_combined_channels_require_both_dates(self):
        self.publish('2026-12-07'); self.publish('2026-12-06',source='x')
        cfg = dict(self.cfg,material_rule=dict(self.cfg['material_rule'],effect_channel='all'))
        with self.assertRaises(RepositoryError): selection.facebook_rules(cfg,'en',now=self.now)

    def test_real_planner_retries_same_slot_without_empty_run(self):
        store = FBAutoPostStore(self.root/'ledger.sqlite3',now_fn=lambda:self.now)
        raw = payload(); raw['metric_window_days']=3
        raw['material_rule'].update(self.cfg['material_rule'])
        actor = ActorScope('test','Test',True,'')
        template = store.create_template(raw,actor,dict(app_id='1479',product='Dramawave',metric_product='Dramawave',metric_platform=0))
        tid=template['id']
        with store.connect() as db:
            db.execute("UPDATE fb_auto_template SET status='enabled' WHERE id=?",(tid,))
        slot=store.enqueue_manual_due_slot(tid,actor,expected_template_version=1,operation_id='readiness-test-operation')
        pages=SimpleNamespace(list_pages=lambda *a,**k:[PageTarget('6',('6',),'11','1','UTC','en',1)],legacy_conflicts=lambda *a:[])
        material=MaterialCandidate('7','story','https://media.test/7.mp4','edit','Story','en',Decimal(60),Decimal(0),None,Decimal(0),None,'1')
        def snapshot(config):
            rules=selection.facebook_rules(config,'en',now=self.now)
            return CandidateSnapshot((material,) if rules.matches('material','story','7') else (),(),())
        materials=SimpleNamespace(candidate_snapshot=snapshot,choose_from=lambda rows,excluded:next((r for r in rows if r.material_id not in excluded),None))
        runtime=Runtime(store,pages,materials,SimpleNamespace(live_enabled=True),None,'fixture',prebuild_enabled=True)
        self.publish('2026-12-06')
        with patch('features.fb_auto_posts.core.load_profiles',return_value=({'pages':{}},{})):
            result=runtime.plan_next('test-worker')
            self.assertEqual(result['status'],'deferred')
            with store.connect() as db:
                due=dict(db.execute('SELECT * FROM fb_auto_due_slot WHERE id=?',(slot['due_slot_id'],)).fetchone())
                self.assertEqual(due['status'],'pending')
                self.assertEqual(due['error_code'],'fb_social_revenue_window_not_ready')
                for table in ('fb_auto_run','fb_auto_task','fb_auto_publish_ledger'):
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0],0)
            self.now += timedelta(hours=8); self.publish('2026-12-07')
            result=runtime.plan_next('test-worker')
            self.assertTrue(result['ok'])
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT status FROM fb_auto_due_slot').fetchone()[0],'prepared')
                self.assertEqual(db.execute('SELECT COUNT(*) FROM fb_auto_run').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT status FROM fb_auto_task').fetchone()[0],'planned')


if __name__=='__main__': unittest.main()
