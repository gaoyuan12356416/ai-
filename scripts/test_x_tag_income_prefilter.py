"""Compare real old/new Tag selection against the same in-memory sources and ledgers."""
from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), os.getenv('X_TEST_BASE', str(here.parent))]
import test_x_auto_post_selector as f
import x_tag_metric_prefilter as change
from features.x_tag_publish import selection as tag
from features.x_material_effects import selection as effects, reuse
from features.x_auto_posts.selector import NoEligibleMaterial

service = NS(TwoStageSelector=tag.ProfileSelector)
change.install(service)


def snapshot(values):
    materials = {('ads_custom_source', str(mid)): (v if isinstance(v, dict) else
                 {'revenue_cents': v}) for mid, v in values.items()}
    return dict(material=materials, drama={}, legacy=True, channels={'material': 'x'},
                meta={'version': 'pinned', 'versions': {'x': 'pinned'}, 'generated_at': 'frozen'})


def rules(low=100, high=None):
    return f.rules(material={'x_effect': {'revenue': {'min': low, 'max': high}},
                             'sort': {'field': 'x_revenue', 'direction': 'desc'},
                             'duration_seconds': {'min': 300, 'max': 1199}})


class Catalog(f.FakeSource):
    schema = 'catalog'

    def __init__(self, fault=None):
        super().__init__([f.drama('C'+str(i)) for i in range(1, 41)], {
            'C'+str(i): [f.material(i*100+1, 'C'+str(i), duration=400)]
            for i in range(1, 41)})
        self.fault = fault
        self.lookups = []

    def _stream_select(self, sql, params):
        assert sql.startswith('SELECT ') and 'ads_custom_source' in sql
        assert sql.count('%s') == len(params) <= 500
        self.lookups.append(params)
        for mid in params:
            if self.fault == 'partial' and mid == 201:
                return
            if self.fault == 'error' and mid == 201:
                raise OSError('interrupted read')
            yield dict(material_id=str(mid), content_id=('C'+str(mid//100)).encode())


class Parity(unittest.TestCase):
    def run_pair(self, values, *, req=None, fault=None, exclude=(), blocked=(), conflict=(),
                 reject=(), cooldown=(), final=(), reserved=False):
        data = snapshot(values)
        outcomes, sources = [], []
        request = req or f.request(rules())
        def fake_reuse(action, **kw):
            self.assertEqual('check', action)
            return dict(blocked=sorted(set(kw['material_ids']).intersection(blocked)))
        for cls in (tag.ProfileSelector, service.TwoStageSelector):
            source = Catalog(fault)
            if final:
                source.blacklists = [f.blacklist(), f.blacklist(materials=final)]
            sources.append(source)
            store = f.FakeStore()
            store.get_task = lambda task_id: NS(account_snapshot={})
            store.full_dramas = lambda *a: {('dramawave', c) for c in exclude}
            store.conflict_once = set(conflict)
            store.cooldown = set(cooldown)
            if reserved:
                store.existing = {'material_id': '101', 'content_id': 'C1'}
            decision = NS(rank=lambda row: (row.get('order', 1), 0),
                          audit=lambda row, **kw: dict(row, **kw))
            def labels(_, candidates):
                return {(d.content_id, 'en'): {'order': 0 if d.content_id == 'C2' else 1}
                        for d in candidates}
            with ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, X_POST_AUTOMATION_INTERNAL_URL='http://localhost',
                                             X_POST_AUTO_INTERNAL_TOKEN='fixture'))
                stack.enter_context(patch.object(tag, 'XPostAutoBridgeClient',
                                                return_value=NS(account_snapshot=lambda _: {})))
                stack.enter_context(patch.object(tag, 'Decision', return_value=decision))
                stack.enter_context(patch('features.x_tag_publish.policy.catalog_labels', labels))
                stack.enter_context(patch.object(effects, 'x_snapshot', return_value=data))
                stack.enter_context(patch.object(reuse, 'client', fake_reuse))
                selector = cls(source, f.MetricWindowRepository(f.FakeMetricStore()),
                               f.FakePublishedHistory(), store, material_validator=f.FakeValidator(rejected=reject))
                try:
                    result = selector.select_and_reserve(request)
                    outcomes.append((result.reservation, result.idempotent, store.reserve_calls))
                except NoEligibleMaterial as exc:
                    outcomes.append((exc.code, False, store.reserve_calls))
                    if change.INCOME_SKIP in exc.rejection_counts:
                        self.assertNotIn(change.INCOME_SKIP, str(exc))
        self.assertEqual(outcomes[0], outcomes[1])
        return outcomes[1][0], sources

    def test_inclusive_known_and_moved_material(self):
        values = {101: 9999, 201: {'revenue_cents': None, 'known': {'revenue_cents': 10000},
                                  'content_id': 'no-longer-the-owner'}, 301: 11000}
        result, (old, new) = self.run_pair(values)
        self.assertEqual(result['material_id'], '201')
        self.assertEqual(new.lookups, [(201, 301)])
        self.assertEqual(new.material_calls, [('C2', 'en')])
        result, _ = self.run_pair(values, req=f.request(rules(100, 110)))
        self.assertEqual(result['material_id'], '301')

    def test_none_has_income(self):
        result, (old, new) = self.run_pair({101: None, 201: 9999})
        self.assertEqual(result, 'x_auto_no_eligible_material')
        self.assertEqual((len(old.material_calls), len(new.material_calls)), (40, 0))

    def test_original_checks_and_reuse_order(self):
        values = {101: 20000, 201: 10000, 301: 16000}
        for kwargs in [dict(exclude=('C2',)), dict(blocked=('201',)), dict(conflict=('201',)),
                       dict(reject=('201',)), dict(final=('C2',)),
                       dict(req=f.request(rules(), batch_full_material_ids=frozenset({'201'}))),
                       dict(req=f.request(rules(), batch_material_usage={'201': 1})),
                       dict(req=f.request(rules(), batch_material_usage={'201': 2,'101': 1,'301': 3})),
                       dict(cooldown=('C2',), req=f.request(replace(rules(),drama=replace(rules().drama,cooldown_days=1))))]:
            with self.subTest(kwargs=list(kwargs)):
                result, _ = self.run_pair(values, **kwargs)
                self.assertEqual(result['material_id'], '101')

    def test_partial_or_failed_lookup_runs_original_path(self):
        for fault in ['error', 'partial']:
            result, (old, new) = self.run_pair({101: 10000, 201: 12000}, fault=fault)
            self.assertEqual(result['material_id'], '201')
            self.assertEqual(old.material_calls, new.material_calls)
            self.assertTrue(new.lookups)

    def test_more_than_one_batch(self):
        values = dict.fromkeys(range(10001, 10501), 11000)
        values[201] = 10000
        result, (_, new) = self.run_pair(values)
        self.assertEqual(result['material_id'], '201')
        self.assertEqual(list(map(len, new.lookups)), [500, 1])

    def test_no_snapshot_or_other_effect_source_does_not_prune(self):
        source = Catalog()
        candidates = [f.drama('C1'), f.drama('C2')]
        for data in [None, dict(snapshot({}), legacy=False),
                     dict(snapshot({}), channels={'material': 'all'})]:
            token = effects.ACTIVE.set(data)
            try:
                self.assertIs(change._income_candidates(source, f.request(rules()), candidates, {}),
                              candidates)
            finally:
                effects.ACTIVE.reset(token)
        self.assertFalse(source.lookups)

    def test_reservation_and_nonpositive_floor_keep_original_path(self):
        for args in [dict(reserved=True), dict(req=f.request(rules(0))), dict(req=f.request(rules(None, 120)))]:
            _, (old, new) = self.run_pair({101: 11000, 201: 13000}, **args)
            self.assertFalse(new.lookups)
            self.assertEqual(old.material_calls, new.material_calls)

    def test_unrelated_scopes_do_not_lookup(self):
        req = f.request(rules())
        context = dict(decision=object())
        data = snapshot({101: 10000})
        obj = object.__new__(service.TwoStageSelector)
        obj.source = Catalog()
        for variant, ctx in [
            (replace(req, candidate_pool={'pool': {}}), context),
            (replace(req, release_anchor=1), context),
            (req, dict(context, hit={'target': {}})),
            (req, dict(decision=NS(prepare=lambda _: None))),
            (replace(req,rules=replace(req.rules,material_products=('Dramawave','Moboreels'))),context),
            (replace(req,rules=replace(req.rules,material=replace(req.rules.material,effect_channel='all'))),context),
            (replace(req,rules=replace(req.rules,drama=replace(req.rules.drama,social_top_percent={'metric':'views','percent':50}))),context)]:
            obj._profile_context = NS(value=ctx)
            token = effects.ACTIVE.set(data)
            try:
                with patch.object(tag.ProfileSelector, '_rank_for_publication', return_value=[]):
                    obj._rank_for_publication(variant, [], {})
            finally:
                effects.ACTIVE.reset(token)
            self.assertFalse(obj.source.lookups)


if __name__ == '__main__':
    unittest.main()
