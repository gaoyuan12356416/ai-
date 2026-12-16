"""Explicit FB material pools: simulated eligibility graphs and real SQLite plans."""
from collections import Counter
from contextlib import closing
from dataclasses import replace
from itertools import product
import json
from pathlib import Path
from random import Random
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.fb_auto_posts import pool_balance
from features.fb_auto_posts.core import ActorScope, FBAutoPostStore
from features.fb_auto_posts.material_quota import EXHAUSTED, MaterialQuota
from features.fb_auto_posts.repositories import CandidateSnapshot, MaterialRepository, PageTarget
from scripts.test_fb_auto_validation import payload
from tests.test_fb_profile_integration import NOW, classification, material, profiles


def first(pid, mids):
    return mids[0]


class MatchingTests(unittest.TestCase):
    def test_small_graphs_against_exhaustive_optimum(self):
        rng = Random(580)
        ids = 'abcd'
        for _ in range(250):
            cap = rng.choice([0, 1, 2, 3])
            prior = {m: rng.randrange(1 + min(2, cap or 2)) for m in ids}
            options = {p: [m for m in ids if rng.random() < .5] for p in range(5)}

            def score(result):
                counts = Counter(prior)
                counts.update(m for m in result if m is not None)
                if cap and max(counts.values()) > cap:
                    return (-1, 0, 0)
                return (sum(counts.values()), sum(v > 0 for v in counts.values()),
                        -sum(v * v for v in counts.values()))

            best = max(score(v) for v in product(*([None] + opts for opts in options.values())))
            actual = pool_balance.match(options, prior, cap, first)
            self.assertTrue(all(m in options[p] for p, m in actual.items()))
            self.assertEqual(score(actual.values()), best, (options, prior, cap, actual))

    def test_rare_and_saturated_materials(self):
        choices = {str(i): ['A', 'B', 'C'] for i in range(247)}
        choices['100'].append('D')
        result = pool_balance.match(choices, {}, 0, first)
        self.assertEqual(result['100'], 'D')
        self.assertEqual(sorted(Counter(result.values()).values()), [1, 82, 82, 82])
        self.assertEqual(len(pool_balance.match(choices, {}, 2, first)), 7)

    def test_continuation_counts_assignments_even_without_cap(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE fb_auto_task(run_id, page_id, material_id, skip_reason)')
            db.executemany('INSERT INTO fb_auto_task VALUES(?,?,?,?)',
                           [(1,'p','A',''), (1,'p','A',''), (1,'q','B','fb_auto_page_task_conflict'),
                            (2,'q','B',''), (1,'r','','skipped')])
            quota = MaterialQuota({'max_pages_per_material':0}, db, 1, track_usage=True)
            self.assertEqual(quota.counts, {'A':1})
            self.assertFalse(quota.full)
            self.assertEqual(pool_balance.match({'n':['A','B']}, quota.counts, quota.limit, first), {'n':'B'})

    def test_maximum_pool_can_cover_every_edit(self):
        opts = tuple(str(i) for i in range(200))
        result = pool_balance.match({str(i):opts for i in range(601)}, {}, 0, first)
        self.assertEqual(sorted(Counter(result.values()).values()), [3]*199 + [4])


class ExplicitPoolPlans(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = FBAutoPostStore(Path(tmp.name) / 'fb.db', now_fn=lambda: NOW)
        self.actor = ActorScope('test', 'Test', True, '')
        self.raw = dict(payload(), message_template='{{m_url}}', video_template='original',
                        material_products=['Moboreels', 'Moboshort'], drama_launch_window_days=0,
                        cooldown_days=30, drama_cooldown_hours=24)
        self.pages = [PageTarget('6', ('6',), str(i), '1', 'UTC', 'en', 1) for i in range(101, 110)]
        self.candidates = [material(1, '101'), material(2, '102'), material(3, '103')]
        self.labels = {}
        self.hold = {}
        self.cool = {}

    def plan(self, kind='material', retry=False):
        tid = self.store.create_template(self.raw, self.actor, dict(app_id='1479', product='Dramawave'))['id']
        slot = 'manual:candidate-pool:balance-fixture'
        ids = [m.material_id for m in self.candidates]
        titles = list(dict.fromkeys(m.content_id for m in self.candidates))
        pool = dict(kind=kind, ids=ids if kind == 'material' else titles)
        frozen = dict(pool=pool, targets=[dict(catalog='moboreels', content_ids=titles)])
        target = dict(candidate_pool=frozen, catalog='moboreels', content_ids=titles, languages=[],
                      request=dict(candidate_pool=pool, expected_version=1, operation_id='balance-fixture'))
        if kind == 'material':
            target['material_ids'] = ids

        def source(cfg):
            self.assertEqual(cfg['_balance_drama_pool'], kind == 'drama')
            if kind == 'material' and len(ids) > 20:
                self.assertGreaterEqual(cfg['_candidate_per_drama'], len(ids))
            # An extra edit of a requested drama is eligible only in drama mode.
            extras = [material(998, 'outside'), material(999, '101')]
            return CandidateSnapshot(tuple(extras + self.candidates), (), (), self.labels)

        pages = SimpleNamespace(list_pages=lambda *a, **kw:self.pages, legacy_conflicts=lambda groups:[])
        repo = SimpleNamespace(candidate_snapshot=source, choose_from=lambda rows, excluded:rows[0])
        profile = profiles({p.page_id:('female','family') for p in self.pages})
        def create():
            return self.store.create_run(tid, slot, 'manual', self.actor, pages, repo, hit_drama=target)
        with patch('features.fb_auto_posts.core.load_profiles', return_value=profile), \
             patch.object(self.store,'_cooldown_material_ids',side_effect=lambda db,p,d:self.hold.get(p,set())), \
             patch.object(pool_balance,'cooldown_content_ids',side_effect=lambda db,p,*a:self.cool.get(p,set())):
            run = create()
            if retry:
                self.assertTrue(create()['idempotent'])
        with self.store.connect() as conn:
            tasks = [dict(row) for row in conn.execute('SELECT * FROM fb_auto_task ORDER BY page_id')]
        self.assertEqual(len(tasks), len(self.pages))
        self.assertEqual({t['run_id'] for t in tasks}, {run['run_id']})
        return tasks

    def test_profile_ties_no_longer_collapse_pool_and_replay_is_idempotent(self):
        self.labels = {('102','en'):classification('female','family')}
        tasks = self.plan(retry=True)
        self.assertEqual(tasks[0]['material_id'], '2')
        self.assertEqual(Counter(r['material_id'] for r in tasks), {'1':3,'2':3,'3':3})
        for task in tasks:
            mid = task['material_id']
            info = json.loads(task['selection_json'])
            self.assertEqual(info['tag_profile']['selected_material_id'], mid)
            self.assertEqual(json.loads(task['moboreels_json'])['material']['material_id'], mid)
            self.assertEqual(info['material_allocation']['assigned_this_pass'], 3)
            self.assertEqual(info['material_allocation']['policy'], pool_balance.POLICY)

    def test_authorization_scope_language_cooldowns_and_cap(self):
        self.raw['max_pages_per_material'] = 1
        self.pages[0] = replace(self.pages[0], eligible_token_count=0)
        self.pages[1] = replace(self.pages[1], language='ja')
        self.hold['103'] = {'1','2','3'}
        self.cool['104'] = {'101','102','103'}
        self.cool['105'] = {'102','103'}
        tasks = self.plan()
        self.assertEqual([t['skip_reason'] for t in tasks[:4]], [
            'fb_page_missing_eligible_token','fb_auto_no_eligible_video',
            'fb_auto_no_video_after_material_cooldown','fb_auto_no_video_after_drama_cooldown'])
        self.assertEqual(tasks[4]['material_id'], '1')
        self.assertEqual(sorted(t['material_id'] for t in tasks if t['material_id']), ['1','2','3'])
        self.assertEqual(sum(t['skip_reason'] == EXHAUSTED for t in tasks), 2)

    def test_many_edits_of_same_drama(self):
        self.candidates = [material(i, '101') for i in range(1, 23)]
        self.pages = [replace(self.pages[0], page_id=str(i)) for i in range(1000, 1022)]
        self.assertEqual(len({r['material_id'] for r in self.plan()}), 22)

    def test_drama_pool_covers_every_edit_and_balances_repeats(self):
        tasks = self.plan(kind='drama', retry=True)
        counts = Counter(t['material_id'] for t in tasks)
        self.assertEqual(set(counts), {'999', '1', '2', '3'})
        self.assertEqual(sorted(counts.values()), [2, 2, 2, 3])
        self.assertEqual(len({t['material_id'] for t in tasks[:4]}), 4)
        for t in tasks:
            mid = t['material_id']
            audit = json.loads(t['selection_json'])
            info = audit['material_allocation']
            self.assertEqual((info['pool_kind'], info['pool_size'], info['distinct_this_pass']), ('drama', 4, 4))
            self.assertEqual(info['assigned_this_pass'], counts[mid])
            self.assertEqual(info['material_id'], audit['tag_profile']['selected_material_id'])
            self.assertEqual(json.loads(t['moboreels_json'])['material']['material_id'], mid)

    def test_single_drama_more_than_twenty_edits(self):
        self.candidates = [material(i, '101') for i in range(1, 26)]
        self.pages = [replace(self.pages[0], page_id=str(i)) for i in range(1000, 1026)]
        tasks = self.plan(kind='drama')
        self.assertEqual({t['material_id'] for t in tasks}, {'999'} | {str(i) for i in range(1, 26)})

    def test_single_page_still_uses_profile_to_break_ties(self):
        self.pages = self.pages[:1]
        self.labels = {('103','en'):classification('female','family')}
        self.assertEqual(self.plan(kind='drama')[0]['material_id'], '3')

    def test_drama_pool_filters_page_holds_before_limiting_options(self):
        self.candidates = [material(i, '101') for i in range(1, 27)]
        self.pages = self.pages[:2]
        for page in self.pages:
            self.hold[page.page_id] = {'999'} | {str(i) for i in range(1, 25)}
        with patch('features.fb_auto_posts.core.candidate_depth', return_value=(2, 2)):
            self.assertEqual({t['material_id'] for t in self.plan(kind='drama')}, {'25', '26'})

    def test_drama_pool_uses_only_eligible_edits_and_respects_quota(self):
        self.raw['max_pages_per_material'] = 1
        self.pages[0] = replace(self.pages[0], eligible_token_count=0)
        self.pages[1] = replace(self.pages[1], language='ja')
        self.cool['103'] = {'101', '102', '103'}
        self.hold['104'] = {'1', '2', '3', '999'}
        self.cool['105'] = {'102', '103'}
        self.hold['105'] = {'999'}
        tasks = self.plan(kind='drama')
        self.assertEqual([r['skip_reason'] for r in tasks[:4]], [
            'fb_page_missing_eligible_token', 'fb_auto_no_eligible_video',
            'fb_auto_no_video_after_drama_cooldown', 'fb_auto_no_video_after_material_cooldown'])
        self.assertEqual(tasks[4]['material_id'], '1')
        self.assertEqual(sorted(t['material_id'] for t in tasks if t['material_id']), ['1', '2', '3', '999'])
        self.assertEqual(sum(t['skip_reason'] == EXHAUSTED for t in tasks), 1)


class DramaCatalogTests(unittest.TestCase):
    def test_mobo_campaign_filters_before_balancing_instead_of_truncating(self):
        from tests.test_fb_mobo_launch_window import MoboLaunchWindowTests
        f = MoboLaunchWindowTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.story(1, f.now)
        f.story(2, f.now)
        for mid in range(3, 32):
            f.db.execute('INSERT INTO ads_custom_source SELECT ?, data_source_id, data_source, product, '
                         'type, is_delete, url, name, tag_name, language, video_duration '
                         'FROM ads_custom_source WHERE id=1', (mid,))
        f.db.execute('UPDATE ads_custom_source SET is_delete=1 WHERE id=4')
        target = dict(catalog='moboreels', content_ids=['101'])
        hit = dict(target, candidate_pool=dict(pool=dict(kind='drama'), targets=[target]))
        cfg = dict(f.config, hit_drama_publish=hit, _candidate_limit=2, _balance_drama_pool=True)
        with patch('features.fb_video_publish.moboreels.institution_id', return_value='scope'):
            ids = {r.material_id for r in f.repo.candidate_snapshot(cfg).candidates}
        self.assertEqual(ids, {str(i) for i in range(1,32)} - {'2','4'})

    def test_dw_scoped_drama_keeps_late_edits_with_and_without_profiles(self):
        from features.fb_auto_posts.validation import normalize_template_payload
        def select(sql, params):
            if 's.data_source_id IN' in sql:
                return [dict(material_id=str(i), content_id='101', media_url=material(i,'101').media_url,
                             language='en', video_duration=60) for i in range(1, 31)]
            if 'MAX(d0.id)' in sql:
                return [dict(content_id='101', language='en', resource_type_v2='1')]
            raise AssertionError(sql)
        mysql = SimpleNamespace(schema='ads', blacklist_schema='ads', select=select)
        metrics = SimpleNamespace(load_metric_window=lambda **_: SimpleNamespace(
            by_drama={}, by_material={}, generation_ids=(), dates=()))
        repo = MaterialRepository(mysql, metrics, now_fn=lambda: NOW)
        target = dict(catalog='dramawave', content_ids=['101'])
        hit = dict(target, candidate_pool=dict(pool=dict(kind='drama'), targets=[target]))
        cfg = normalize_template_payload(payload())
        cfg.update(app_id='1479', product='Dramawave', metric_product='Dramawave', metric_platform=0,
                   language='en', hit_drama_publish=hit, _candidate_limit=2, _balance_drama_pool=True,
                   drama_cooldown_hours=24)
        with patch('features.fb_auto_posts.profile_selection.load_classifications', return_value={}):
            for use_profile in (False, True):
                rows = repo.candidate_snapshot(dict(cfg, _profile_selection=use_profile)).candidates
                self.assertEqual(len(rows), 30)
