import concurrent.futures
from decimal import Decimal
import sys
from pathlib import Path
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from x_tag_metric_prefilter import CandidateSource, MetricReader, install


class Totals:
    def __init__(self, spend=0, roas=None):
        self.spend, self.d0_roas = Decimal(spend), roas


class Range:
    def __init__(self, minimum=None, maximum=None):
        self.minimum, self.maximum = minimum, maximum
    def contains(self, value):
        if self.minimum is None and self.maximum is None:
            return True
        return (value is not None
                and (self.minimum is None or value >= self.minimum)
                and (self.maximum is None or value <= self.maximum))


class NoMaterial(RuntimeError):
    def __init__(self):
        self.rejection_counts = {}
        super().__init__('no material')


class Source:
    def __init__(self):
        self.calls = []
    def list_material_rows(self, **kwargs):
        self.calls.append(kwargs)
        return [kwargs['content_id']]


class Selector:
    def _rank_for_publication(self, request, candidates, rejection_counts):
        return sorted(candidates, key=lambda item: item.rank)

    def _select_with_effects(self, request, *, reserve):
        snapshot = self.metrics.load(content_ids=request.content_ids)
        candidates = []
        for content_id in request.content_ids:
            candidates.extend(self.source.list_material_rows(content_id=content_id, language='ja'))
        # Stand-in for the unchanged selector's numeric eligibility stage.
        candidates = [cid for cid in candidates
                      if request.rules.material.spend.contains(snapshot.by_material.get((cid, '1'), Totals()).spend)
                      and request.rules.material.d0_roas.contains(snapshot.by_material.get((cid, '1'), Totals()).d0_roas)]
        if not candidates:
            raise NoMaterial()
        return candidates


def request(*, spend=400, roas=None, products=('Dramawave',), content_ids=('a', 'b', 'c')):
    return types.SimpleNamespace(task_id=1, content_ids=content_ids,
        rules=types.SimpleNamespace(material_products=products, material=types.SimpleNamespace(
            spend=Range(spend), d0_roas=Range(roas))))


def snapshot(values):
    return types.SimpleNamespace(by_material={(k, '1'): v for k, v in values.items()})


class Tests(unittest.TestCase):
    def make_selector(self, data):
        service = types.SimpleNamespace(TwoStageSelector=Selector)
        with patch.dict(sys.modules, {
            'features.x_auto_posts.repositories': types.SimpleNamespace(MetricTotals=Totals),
            'features.x_auto_posts.selector': types.SimpleNamespace(NoEligibleMaterial=NoMaterial),
        }):
            install(service)
        selector = service.TwoStageSelector()
        selector.source = Source()
        selector.metrics = types.SimpleNamespace(load=lambda **kw: data)
        return selector

    def test_same_order_and_winners_with_far_fewer_source_reads(self):
        ids = tuple(str(i) for i in range(2000))
        data = snapshot({'3': Totals(500), '1700': Totals(400), '1999': Totals(399)})
        req = request(content_ids=ids)
        fast = self.make_selector(data)
        slow = Selector(); slow.source = Source(); slow.metrics = fast.metrics
        self.assertEqual(fast._select_with_effects(req, reserve=False),
                         slow._select_with_effects(req, reserve=False))
        self.assertEqual(len(fast.source.calls), 2)
        self.assertEqual(len(slow.source.calls), 2000)

    def test_zero_metric_materials_preserved_without_positive_threshold(self):
        fast = self.make_selector(snapshot({}))
        self.assertEqual(fast._select_with_effects(request(spend=None), reserve=False), ['a', 'b', 'c'])
        self.assertEqual(len(fast.source.calls), 3)

    def test_roas_boundary_and_zero_spend_null(self):
        fast = self.make_selector(snapshot({'a': Totals(10, Decimal(20)), 'b': Totals(10, Decimal(19))}))
        self.assertEqual(fast._select_with_effects(request(spend=None, roas=20), reserve=False), ['a'])
        self.assertEqual(len(fast.source.calls), 1)

    def test_missing_ready_day_propagates_and_never_scans_or_caches(self):
        fast = self.make_selector(snapshot({}))
        def unavailable(**kwargs): raise RuntimeError('metric_window_not_ready')
        fast.metrics.load = unavailable
        with self.assertRaisesRegex(RuntimeError, 'metric_window_not_ready'):
            fast._select_with_effects(request(), reserve=True)
        self.assertEqual(fast.source.calls, [])
        fast.metrics.load = lambda **kw: snapshot({'b': Totals(401)})
        self.assertEqual(fast._select_with_effects(request(), reserve=True), ['b'])

    def test_mobo_keeps_its_existing_separate_path(self):
        for products in [('Moboreels',), ('社媒moboreel',), ('Dramawave', '社媒moboreel')]:
            fast = self.make_selector(snapshot({'a': Totals(500)}))
            self.assertEqual(fast._select_with_effects(request(products=products), reserve=False), ['a'])
            self.assertEqual(len(fast.source.calls), 3)

    def test_snapshot_and_selector_not_mutated_across_concurrent_accounts(self):
        data = snapshot({'a': Totals(500), 'b': Totals(100)})
        fast = self.make_selector(data)
        reqs = [request(spend=value) for value in [400, 50] * 8]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            actual = list(pool.map(lambda req: fast._select_with_effects(req, reserve=False), reqs))
        self.assertEqual(actual, [['a'], ['a', 'b']] * 8)
        self.assertIsInstance(fast.source, Source)
        self.assertEqual(len(data.by_material), 2)

    def test_empty_selection_explains_prefilter_without_inventing_source_counts(self):
        fast = self.make_selector(snapshot({}))
        with self.assertRaises(NoMaterial) as ctx:
            fast._select_with_effects(request(), reserve=False)
        self.assertEqual(ctx.exception.rejection_counts, {'drama_without_eligible_material_metrics': 3})
        self.assertIn('3 部剧', str(ctx.exception))

    def test_fixed_weight_ranking_preserves_viable_order_and_skips_useless_labels(self):
        fast = self.make_selector(snapshot({}))
        fast.source = CandidateSource(fast.source)
        fast.source.allowed_content_ids = {'b', 'c'}
        fast._profile_context = types.SimpleNamespace(value={'decision': object()})
        candidates = [types.SimpleNamespace(content_id=cid, rank=rank)
                      for cid, rank in [('a', 0), ('b', 2), ('c', 1)]]
        with patch.dict(sys.modules, {'features.social_material_effects.percentile':
                types.SimpleNamespace(rules_enabled=lambda rules: False)}):
            actual = fast._rank_for_publication(request(), candidates, {})
        self.assertEqual([d.content_id for d in actual], ['c', 'b'])
        self.assertEqual(fast.source.ranking_skipped, 1)

    def test_percentile_and_candidate_dependent_profiles_keep_all_ranking_inputs(self):
        for percentile, decision in [(True, object()), (False, types.SimpleNamespace(prepare=lambda rows: None))]:
            fast = self.make_selector(snapshot({}))
            fast.source = CandidateSource(fast.source)
            fast.source.allowed_content_ids = {'b'}
            fast._profile_context = types.SimpleNamespace(value={'decision': decision})
            candidates = [types.SimpleNamespace(content_id=cid, rank=rank)
                          for cid, rank in [('a', 0), ('b', 1)]]
            with patch.dict(sys.modules, {'features.social_material_effects.percentile':
                    types.SimpleNamespace(rules_enabled=lambda rules: percentile)}):
                actual = fast._rank_for_publication(request(), candidates, {})
            self.assertEqual([d.content_id for d in actual], ['a', 'b'])
            self.assertEqual(fast.source.ranking_skipped, 0)


if __name__ == '__main__': unittest.main()
