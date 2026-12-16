"""Run ordinary manual Mobo plans through native SQLite task creation."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from features.fb_auto_posts import mobo_allocation
from features.fb_auto_posts.core import ActorScope, FBAutoPostStore
from features.fb_auto_posts.repositories import CandidateSnapshot, PageTarget
from scripts.test_fb_auto_validation import payload
from tests.test_fb_profile_integration import NOW, classification, material, profiles


class PaidBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = FBAutoPostStore(Path(tmp.name) / 'tasks.sqlite3', now_fn=lambda: NOW)
        self.actor = ActorScope('test', 'Test', True, '')
        raw = dict(payload(), message_template='{{m_url}}', video_template='original',
                   material_products=['Moboreels','Moboshort'], drama_launch_window_days=0,
                   cooldown_days=30, drama_cooldown_hours=48)
        self.raw = raw
        self.template = self.store.create_template(raw, self.actor, dict(app_id='1479',product='Dramawave'))['id']
        self.pages = [PageTarget('6', ('6',), pid, '1', 'UTC', 'en', 1) for pid in ('11','12','13','14')]
        self.pool = SimpleNamespace(list_pages=lambda *a, **kw:self.pages, legacy_conflicts=lambda groups:[])
        self.candidates = (material(1,'101'), material(2,'102'))
        self.labels = {('101','en'):classification('male','revenge'), ('102','en'):classification('female','family')}
        self.profile = profiles({'12':('female','family'), '13':('male','revenge')})
        self.dates = ('2026-11-11',)

    def plan(self, slot, *, patch_profile=True):
        def source(config):
            self.assertTrue(config['_profile_selection'])
            return CandidateSnapshot(self.candidates, (), self.dates, self.labels)
        with patch('features.fb_auto_posts.core.load_profiles', return_value=self.profile) as loader:
            run = self.store.create_run(self.template,slot,'manual',self.actor,self.pool,
                                        SimpleNamespace(candidate_snapshot=source))
            if not patch_profile:
                loader.assert_not_called()
        with self.store.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                'SELECT page_id,material_id,content_id,status,skip_reason,selection_json FROM fb_auto_task WHERE run_id=?',
                (run['run_id'],))]
        return run, {r['page_id']:r for r in rows}

    def test_profile_pages_beat_unprofiled_pages_and_repeat_run_is_idempotent(self):
        self.pages.append(replace(self.pages[0],page_id='15',eligible_token_count=0))
        first, rows = self.plan('batch-one')
        self.assertEqual((rows['12']['material_id'],rows['13']['material_id']),('2','1'))
        self.assertEqual([rows[p]['skip_reason'] for p in ('11','14')],[mobo_allocation.EXHAUSTED]*2)
        self.assertEqual(rows['15']['skip_reason'],'fb_page_missing_eligible_token')
        detail = self.store.get_run(first['run_id'], self.actor)['run']
        self.assertEqual({r['page_id'] for r in detail['skipped_pages']
                          if r.get('message') == mobo_allocation.EXHAUSTED_TEXT}, {'11','14'})
        for pid in ('12','13'):
            evidence = json.loads(rows[pid]['selection_json'])
            self.assertTrue(evidence['tag_profile']['profile_matched'])
            self.assertEqual(evidence['mobo_allocation']['metric_dates'],list(self.dates))
        replay, replay_rows = self.plan('batch-one', patch_profile=False)
        self.assertTrue(replay['idempotent'])
        self.assertEqual((first['run_id'], rows), (replay['run_id'],replay_rows))
        # A fresh run can use these originals on different Pages. Same-Page
        # cooldown prevents simply assigning the same pair again.
        self.pages = [self.pages[0], self.pages[3]]
        _, later = self.plan('batch-two')
        self.assertEqual({r['material_id'] for r in later.values()}, {'1','2'})

    def test_paid_order_in_matching_tier_and_scoped_fallback(self):
        self.pages = self.pages[:2]
        self.candidates = (material(1,'101'),material(2,'102'),material(3,'102'),material(4,'103'))
        self.labels[('103','en')] = self.labels[('102','en')]
        _, rows = self.plan('batch-three')
        self.assertEqual((rows['12']['material_id'], rows['11']['material_id']), ('2','1'))
        audit = json.loads(rows['11']['selection_json'])['tag_profile']
        self.assertFalse(audit['profile_matched'])
        self.assertEqual(audit['fallback_reason'],'no_revenue_history')

    def test_reassigning_flexible_owner_can_fill_an_extra_page(self):
        owners = {}
        mobo_allocation._extend_matching({'A':['1','2'],'B':['2','3'],'C':['1']}, ['A','B','C'], owners,
                                         {'1':1,'2':1,'3':1})
        self.assertEqual(owners, {'1':['C'],'2':['A'],'3':['B']})

    def test_configured_capacity_and_explicit_unlimited(self):
        self.candidates = self.candidates[:1]
        for limit, expected in [(2,2), (0,4)]:
            with self.subTest(limit=limit):
                self.template = self.store.create_template(dict(self.raw,max_pages_per_material=limit),
                    self.actor, dict(app_id='1479',product='Dramawave'))['id']
                self.pages = [replace(p,page_id=str(100*(limit+1)+i)) for i,p in enumerate(self.pages)]
                _, rows = self.plan('limit-'+str(limit))
                picked = [r for r in rows.values() if r['material_id']]
                self.assertEqual(len(picked), expected)
                self.assertTrue(all(r['material_id']=='1' for r in picked))
                self.assertEqual(json.loads(picked[0]['selection_json'])['mobo_allocation']['max_pages_per_material'],limit)

    def test_paid_repeat_templates_cover_eligible_edits_even_with_identical_portraits(self):
        from collections import Counter
        for limit in (0, 3):
            self.template = self.store.create_template(dict(self.raw, max_pages_per_material=limit),
                self.actor, dict(app_id='1479',product='Dramawave'))['id']
            self.candidates = (material(1,'101'),material(2,'101'),material(3,'102'))
            self.pages = [replace(self.pages[0], page_id=str(100*(limit+1)+i)) for i in range(8)]
            self.profile = profiles({p.page_id:('male','revenge') for p in self.pages})
            _, rows = self.plan('balanced-'+str(limit))
            picks = [rows[p.page_id]['material_id'] for p in self.pages]
            self.assertEqual(set(picks[:3]), {'1','2','3'})
            self.assertEqual(sorted(Counter(picks).values()), [2,3,3])
            self.assertTrue(all('mobo_allocation' in json.loads(t['selection_json']) for t in rows.values()))

    def test_capacity_matching_can_move_one_of_multiple_owners(self):
        choices = {'A':['1','2'],'B':['1'],'C':['1']}
        owners = {}
        mobo_allocation._extend_matching(choices, choices, owners, {'1':2,'2':1})
        self.assertEqual(set(owners['1']), {'B','C'})
        self.assertEqual(owners['2'], ['A'])
