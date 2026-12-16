"""Temp DB tests for the real FB planner and the waiting-Page continuation."""
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import test_fb_mobo_upcoming as fixture
from features.fb_auto_posts import upcoming, target_schedule
from features.fb_auto_posts.core import ActorScope, FBAutoPostStore
from features.fb_auto_posts.repositories import CandidateSnapshot, MaterialCandidate
from features.fb_auto_posts.service import Runtime
from scripts.test_fb_auto_validation import payload


class Materials(fixture.Materials):
    def __init__(self, epoch):
        super().__init__()
        self.mysql = SimpleNamespace(schema='test', blacklist_schema='test', select=self.select)
        self.blocked = []
        self.dramas = {'A': ('en', epoch+7200), 'B': ('en', epoch+86400),
                       'C': ('en', epoch+86401), 'D': ('fr', epoch+1000)}
        self.rows = {'A': '101', 'C': '301'}
        self.reads = []

    def select(self, query, args):
        if 'ads_facebook_post_blacklist' in query:
            return self.blocked
        app_id, start, end = args
        self.reads.append((start, end))
        return [dict(content_id=cid, language=lang, deploy_time=at, series_code='s'+cid)
                for cid,(lang,at) in self.dramas.items() if start < at <= end]

    def candidate_snapshot(self, config):
        items = tuple(MaterialCandidate(mid, cid, 'https://example.com/file.mp4', 'video', 'story', lang,
                                        Decimal(400), None, None, None, None, '1', deploy_time=at)
                      for cid,mid in self.rows.items() for lang,at in [self.dramas[cid]]
                      if lang == config['language'])
        return CandidateSnapshot(items, (), ())


class Prelaunch(unittest.TestCase):
    auto = fixture.UpcomingPageTests.auto
    detail = fixture.UpcomingPageTests.detail

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = datetime(2026,11,20,16,tzinfo=timezone.utc)
        self.epoch = int(self.now.timestamp())
        self.now -= timedelta(hours=1)
        self.store = FBAutoPostStore(Path(tmp.name)/'fb.sqlite3', now_fn=lambda: self.now)
        self.pages, self.materials = fixture.Pages(), Materials(self.epoch)
        self.pages.rows[1] = replace(self.pages.rows[1], language='en')
        raw = dict(payload(), material_products=['Dramawave'], drama_launch_window_days='-1~0',
                   schedule={'mode':'random','daily_count':1,'start':'08:00','end':'22:00'},
                   cooldown_days=0, drama_cooldown_hours=24)
        self.actor = ActorScope('u','owner',False,'248')
        self.template = self.store.create_template(raw, self.actor, {'product':'Dramawave','app_id':'1479'})['id']
        self.store.set_template_status(self.template, True, self.actor, 1)
        self.now += timedelta(hours=1)
        self.runtime = Runtime(self.store, self.pages, self.materials, SimpleNamespace(live_enabled=True),
                               SimpleNamespace(), 'TEST', prebuild_enabled=True)

    def start(self):
        self.store.enqueue_due_slots(live_enabled=True, prebuild_days_ahead=1)
        self.now += timedelta(minutes=20)
        return self.runtime.plan_next('planner')['run_id']

    def test_late_release_uses_unbound_slot_once_across_midnight(self):
        rid = self.start()
        detail = self.detail(rid)
        self.assertEqual([t['content_id'] for t in detail['tasks']], ['A'])
        self.assertEqual(detail['release_coverage']['unassigned'], ['B','D'])
        self.assertEqual(detail['release_coverage']['no_language_page'], ['D'])
        self.assertEqual(detail['waiting_pages'][0]['page_id'], '12')
        self.assertIn('B', detail['waiting_pages'][0]['reason'])
        self.assertFalse(self.runtime.plan_next('planner')['claimed'])
        self.now += timedelta(hours=26)
        self.materials.rows['B'] = '201'
        self.assertEqual(self.runtime.plan_next('planner')['run_id'], rid)
        detail = self.detail(rid)
        self.assertEqual([t['content_id'] for t in detail['tasks']], ['A','B'])
        self.assertNotIn('waiting_pages', detail)
        self.assertEqual(set(self.materials.reads), {(self.epoch-1,self.epoch+86400)})
        self.assertEqual(detail['tasks'][1]['planned_publish_at_utc'], self.now.isoformat())
        self.assertIsNone(upcoming.claim(self.store, 60))
        with self.store.connect() as conn:
            slot = fixture.daily.slot_binding(conn, target_schedule.source_key(self.template), '2026-11-21','12',0)
            self.assertEqual(slot['native_id'], str(detail['tasks'][1]['id']))

    def test_all_ready_are_distinct_and_outside_boundary_is_excluded(self):
        self.materials.rows['B'] = '201'
        self.materials.dramas['E'] = ('en', self.epoch)
        self.materials.rows['E'] = '501'
        detail = self.detail(self.start())
        self.assertEqual({t['content_id'] for t in detail['tasks']}, {'A','B'})
        self.assertEqual(detail['release_coverage']['total'], 3)

    def test_prelaunch_covers_stories_then_rotates_edits_without_cap(self):
        self.pages.rows = [replace(self.pages.rows[0], page_id=str(i)) for i in range(11, 19)]
        self.materials.rows['B'] = '201'
        original = self.materials.candidate_snapshot
        def many(config):
            snap = original(config)
            return replace(snap, candidates=snap.candidates + (
                replace(snap.candidates[0], material_id='102'),))
        self.materials.candidate_snapshot = many
        tasks = self.detail(self.start())['tasks']
        self.assertEqual({t['content_id'] for t in tasks[:2]}, {'A', 'B'})
        picks = [t['material_id'] for t in tasks]
        self.assertEqual(set(picks[:3]), {'101','102','201'})
        self.assertEqual(sorted(picks.count(k) for k in set(picks)), [2,3,3])

    def test_expiry_and_late_blacklist_are_respected(self):
        rid = self.start()
        self.materials.rows['B'] = '201'
        self.materials.blocked = [dict(type=0,content_id='sB')]
        self.now += timedelta(hours=2)
        self.runtime.plan_next('planner')
        self.assertNotIn('B', [t['content_id'] for t in self.detail(rid)['tasks']])
        self.assertIsNone(upcoming.claim(self.store,60))

    def test_expired_window_does_not_consume_new_day_material(self):
        self.materials.rows.clear()
        rid = self.start()
        self.now += timedelta(hours=49)
        self.materials.rows = {'A':'101','B':'201','C':'301'}
        self.runtime.plan_next('planner')
        self.assertEqual([t['status'] for t in self.detail(rid)['tasks']], ['skipped','skipped'])
        self.assertIsNone(upcoming.claim(self.store,60))

    def test_real_repository_reads_every_same_language_id_without_rolling_dates(self):
        from features.fb_auto_posts.validation import normalize_template_payload
        from features.fb_auto_posts.release_coverage import discover
        from features.fb_auto_posts.repositories import MaterialRepository
        config = normalize_template_payload(dict(payload(), drama_launch_window_days='-1~0',
                                                   material_products=['Dramawave']))
        config.update(app_id='1479', product='Dramawave', metric_product='Dramawave',
                      metric_platform=0, language='en', _candidate_per_drama=20)
        self.now += timedelta(hours=27)
        plan, lookup = discover(self.materials, config, self.now, ('2026-11-21',0), None)
        config.update(_dw_plan=plan, _window_metadata=lookup)
        queries = []
        def select(sql, args):
            self.assertIn('s.data_source_id IN', sql)
            cid = args[1]
            queries.append(cid)
            return [dict(material_id=str(i), content_id=cid, media_url='https://example.com/file.mp4',
                         language='en', video_duration=400) for i in
                    (range(1, 101) if cid == 'A' else [101])]
        mysql = SimpleNamespace(schema='test', blacklist_schema='test', select=select)
        metrics = SimpleNamespace(load_metric_window=lambda **_: SimpleNamespace(
            by_drama={}, by_material={}, generation_ids=(), dates=()))
        repo = MaterialRepository(mysql, metrics, now_fn=lambda: self.now,
                                  candidate_limit=40, metric_prefilter_batch_size=1)
        chosen = repo.candidate_snapshot(config)
        self.assertEqual(queries, ['A','B'])
        self.assertEqual({m.content_id for m in chosen.candidates}, {'A','B'})

    def test_unknown_same_day_receipt_fences_late_fill(self):
        rid = self.start()
        self.now += timedelta(hours=26)
        self.materials.rows['B'] = '201'
        with self.store.connect() as conn:
            conn.execute("UPDATE fb_auto_task SET status='unknown',page_id='12',started_at_utc=? WHERE run_id=?",
                         (self.now.isoformat(),rid))
        self.runtime.plan_next('planner')
        self.assertFalse(any(t['status']=='planned' for t in self.detail(rid)['tasks']))
