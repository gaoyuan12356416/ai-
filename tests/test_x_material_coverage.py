"""Run the X Tag selector with disposable reservations and no external grants."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from features.publish_candidate_pool import POLICY
from features.x_auto_posts.core import XAutoPostStore
from features.x_auto_posts.selector import NoEligibleMaterial
from features.x_tag_publish.selection import ProfileSelector
from scripts.test_x_auto_post_selector import (
    FakeMetricStore, FakeSource, FakeValidator, NOW, drama, material, request, rules, selector,
)


class Coverage(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.store = XAutoPostStore(Path(stack.enter_context(tempfile.TemporaryDirectory())) / 'auto.sqlite3',
                                    now_fn=lambda: NOW)
        stack.enter_context(patch.dict(os.environ, X_POST_AUTOMATION_INTERNAL_URL='http://fixture',
                                     X_POST_AUTO_INTERNAL_TOKEN='fixture'))
        client = stack.enter_context(patch('features.x_tag_publish.selection.XPostAutoBridgeClient'))
        client.return_value.account_snapshot.side_effect = lambda a: {'id':a}
        stack.enter_context(patch('features.x_tag_publish.policy.catalog_labels', return_value={}))
        stack.enter_context(patch('features.x_tag_publish.policy.portrait_snapshot', return_value=({}, {})))
        self.broker = stack.enter_context(patch('features.x_material_effects.reuse.client',
                                                 return_value={'ok':True, 'blocked':[]}))
        self.edits = [('101','C1'), ('102','C1'), ('201','C2'), ('301','C3'), ('401','C4')]
        self.validator = FakeValidator()

    def plan(self, cap=10, size=8, *, kind='material', edits=None):
        edits = edits or self.edits
        accounts = [str(100+i) for i in range(size)]
        cfg = dict(account_ids=accounts, language_source='account', body_template='{{desc}}',
                   batch_material_account_limit=cap, drama_rule={}, material_rule={},
                   schedule={'mode':'random','daily_count':1})
        template = self.store.create_template(name='coverage', config=cfg, confirmation={'accepted':True})
        titles = list(dict.fromkeys(cid for _,cid in edits))
        ids = [mid for mid,_ in edits] if kind == 'material' else titles
        pool = dict(policy=POLICY, targets=[dict(catalog='dramawave', content_ids=titles)],
                    account_ids=accounts, pool=dict(kind=kind, ids=ids))
        if kind == 'auto':
            self.store.set_template_enabled(template.id, True, expected_version=template.version)
        explicit = kind in ('material', 'drama')
        run = self.store.create_run(run_key='run-' + str(template.id), template_id=template.id,
                                    template_version=template.version, trigger_type='auto' if kind == 'auto' else 'manual',
                                    scheduled_at_utc=NOW, shanghai_date='2026-08-05', publish_time='18:00',
                                    blacklist_snapshot={'candidate_pool':pool} if explicit else {})
        self.run_id = run.id
        src = FakeSource([drama(d) for d in titles],
                         {d:[material(mid,d) for mid,c in edits if c==d] for d in titles})
        # A same-title edit is allowed only for drama pools. Other languages
        # and titles outside the pool must never enter either path.
        src.materials['C1'] += [material('103','C1'), material('104','C1',language='ja')]
        if explicit:
            src.dramas.append(drama('C0'))
            src.materials['C0'] = [material('100','C0')]
        base = selector(src, FakeMetricStore())
        self.sel = ProfileSelector(src,base.metrics,base.history,self.store,material_validator=self.validator)
        return [self.store.create_task(run_id=run.id,account_id=a,language='en',
                                       account_snapshot={'language_source':'account','drama_language':'en'})
                for a in accounts]

    def choose(self, task, rule=None):
        req = request(rule,run_id=task.run_id,task_id=task.id,account_id=task.account_id,
                      template_id=task.template_id,template_version=task.template_version)
        try:
            self.sel.select_and_reserve(req)
        except NoEligibleMaterial:
            return '-'
        return self.store.get_task(task.id).material_id

    def test_balances_across_titles_and_edits_before_repeating(self):
        for cap in (2,10):
            tasks = self.plan(cap)
            picked = list(map(self.choose,tasks))
            self.assertEqual(picked, ['101','102','201','301','401','101','102','201'])
            self.assertEqual(self.choose(tasks[0]), '101')
            self.assertEqual(self.store.batch_material_usage(self.run_id,'999'),Counter(picked))
            for i,task in enumerate(tasks):
                evidence = self.store.get_task(task.id).selection['material_allocation']
                self.assertEqual(evidence['material_id'],picked[i])
                self.assertEqual(evidence['prior_accounts'],int(i>=5))

    def test_all_workers_start_with_the_same_stale_counts(self):
        tasks = self.plan(cap=10,size=8)
        barrier = Barrier(len(tasks))
        original = self.store.batch_material_usage
        def same_start(run_id, account):
            counts = original(run_id,account)
            barrier.wait(timeout=20)
            return counts
        with patch.object(self.store,'batch_material_usage',side_effect=same_start):
            with ThreadPoolExecutor(max_workers=len(tasks)) as workers:
                picks = list(workers.map(self.choose,tasks))
        self.assertEqual(sorted(Counter(picks).values()),[1,1,2,2,2])
        self.assertNotIn('-',picks)
        self.assertEqual(sum(call.args[0]=='reserve' for call in self.broker.call_args_list),8)

    def test_skip_unavailable_and_recheck_cooldown_without_losing_last_choice(self):
        tasks = self.plan(cap=2,size=4)
        self.validator.rejected = {'102','201'}
        self.assertEqual(self.choose(tasks[0]),'101')
        with patch.object(self.store,'cooldown_content_ids',return_value={'C3','C4'}):
            self.assertEqual(self.choose(tasks[1],rules(drama={'cooldown_days':1})),'101')
            self.assertEqual(self.choose(tasks[2],rules(drama={'cooldown_days':1})),'-')
        self.assertEqual(self.choose(tasks[3]),'301')
        self.assertNotIn('103',self.validator.calls)

    def test_single_copy_and_single_material_are_unchanged(self):
        for kw, expected in [
                (dict(cap=1), ['101','102','201','301','401','-']),
                (dict(cap=2,edits=[('101','C1')]), ['101','101','-','-','-','-'])]:
            tasks = self.plan(size=6,**kw)
            self.assertEqual(list(map(self.choose,tasks)),expected)
            self.assertNotIn('material_allocation',self.store.get_task(tasks[0].id).selection)

    def test_drama_pool_uses_all_titles_and_edits_before_reuse(self):
        tasks = self.plan(cap=2, size=13, kind='drama')
        first = ['101', '102', '103', '201', '301', '401']
        picked = list(map(self.choose, tasks))
        self.assertEqual(picked, first * 2 + ['-'])
        self.assertEqual(self.choose(tasks[0]), '101')
        self.assertEqual(self.store.batch_material_usage(self.run_id, '999'), Counter(first * 2))
        for i, task in enumerate(tasks[:-1]):
            info = self.store.get_task(task.id).selection['material_allocation']
            self.assertEqual((info['material_id'], info['prior_accounts']), (picked[i], i // len(first)))

    def test_single_drama_is_not_a_single_material(self):
        tasks = self.plan(cap=3, size=8, kind='drama', edits=[('101','C1'), ('102','C1')])
        self.assertEqual(list(map(self.choose, tasks)), ['101','102','103','101','102','103','101','102'])

    def test_drama_pool_keeps_single_account_cap_and_rejects_bad_edits(self):
        self.validator.rejected = {'102', '201'}
        tasks = self.plan(cap=1, size=5, kind='drama')
        self.assertEqual(list(map(self.choose, tasks)), ['101','103','301','401','-'])
        self.assertNotIn('104', self.validator.calls)
        self.assertNotIn('100', self.validator.calls)

    def test_concurrent_drama_accounts_reconsider_stale_usage(self):
        tasks = self.plan(cap=3, size=9, kind='drama')
        barrier = Barrier(len(tasks))
        def stale(run_id, account):
            barrier.wait(timeout=20)
            return {}
        with patch.object(self.store, 'batch_material_usage', side_effect=stale):
            with ThreadPoolExecutor(max_workers=len(tasks)) as workers:
                picked = list(workers.map(self.choose, tasks))
        self.assertEqual(sorted(Counter(picked).values()), [1,1,1,2,2,2])
        self.assertNotIn('-', picked)
        self.assertEqual(self.store.batch_material_usage(self.run_id, '999'), Counter(picked))
        self.assertEqual(sum(call.args[0] == 'reserve' for call in self.broker.call_args_list), len(tasks))

    def test_automatic_templates_balance_across_titles_and_keep_the_cap(self):
        for kind in ('auto', 'run-now'):
            tasks = self.plan(cap=2, size=13, kind=kind)
            first = ['101','102','103','201','301','401']
            window = rules(material_window_days=30)
            self.assertEqual([self.choose(t, window) for t in tasks], first * 2 + ['-'])
            self.assertEqual(self.choose(tasks[0], window), first[0])
            self.assertEqual(self.store.batch_material_usage(self.run_id, '999'), Counter(first * 2))
            for i, task in enumerate(tasks[:-1]):
                info = self.store.get_task(task.id).selection['material_allocation']
                self.assertEqual(info['prior_accounts'], i // len(first))

    def test_automatic_legacy_history_still_forbids_reuse(self):
        tasks = self.plan(cap=3, size=7, kind='auto')
        self.assertEqual(list(map(self.choose, tasks)), ['101','102','103','201','301','401','-'])

    def test_automatic_filters_on_each_account_before_balancing(self):
        tasks = self.plan(cap=1, size=5, kind='auto')
        self.validator.rejected = {'102', '201'}
        with patch.object(self.store, 'full_dramas', return_value={('dramawave','C1')}):
            self.assertEqual(self.choose(tasks[0]), '301')
        self.assertEqual(list(map(self.choose, tasks[1:])), ['101','103','401','-'])
        self.assertNotIn('104', self.validator.calls)

    def test_concurrent_automatic_workers_recheck_prior_accounts(self):
        tasks = self.plan(cap=3, size=10, kind='auto')
        barrier = Barrier(len(tasks))
        def stale(run_id, account):
            barrier.wait(timeout=20)
            return {}
        with patch.object(self.store, 'batch_material_usage', side_effect=stale):
            with ThreadPoolExecutor(max_workers=len(tasks)) as workers:
                window = rules(material_window_days=30)
                results = list(workers.map(lambda t: self.choose(t, window), tasks))
        self.assertEqual(sorted(Counter(results).values()), [1,1,2,2,2,2])
        self.assertNotIn('-', results)
        self.assertEqual(self.store.batch_material_usage(self.run_id, '999'), Counter(results))

    def test_changed_load_can_still_fill_an_account_with_only_one_choice(self):
        tasks = self.plan(cap=2,size=3)
        self.validator.rejected = {'102','201','301','401'}
        with patch.object(self.store,'batch_material_usage',return_value={}):
            self.assertEqual(list(map(self.choose,tasks)),['101','101','-'])
        self.assertEqual(self.store.get_task(tasks[1].id).selection['material_allocation']['prior_accounts'],1)
