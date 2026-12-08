"""Offline parity checks against X_TAG_SELECTION_BASE's real selector code."""
import copy
from dataclasses import replace
import os
from pathlib import Path
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, os.environ['X_TAG_SELECTION_BASE'])
import test_x_auto_post_selector as fixture
from features.x_auto_posts.selector import TwoStageSelector, NoEligibleMaterial
from x_tag_metric_prefilter import install

assert hasattr(TwoStageSelector, '_select_with_effects'), 'test the actual deployed composite'
service = types.SimpleNamespace(TwoStageSelector=TwoStageSelector)
install(service)


class Store(fixture.FakeStore):
    def cooldown_content_ids(self, *, account_id, **kwargs):
        return super().cooldown_content_ids(**kwargs)


class Tests(unittest.TestCase):
    def compare(self, *, material_rule=None, sources=None, metric_rows=None,
                store=None, history=None, validator=None, rule=None):
        day = fixture.complete_beijing_dates(fixture.NOW, 7)[0]
        sources = sources or fixture.FakeSource(
            [fixture.drama('C' + str(i)) for i in range(1, 51)],
            {'C1': [fixture.material(101, 'C1')], 'C2': [fixture.material(201, 'C2'), fixture.material(202, 'C2')]})
        metric_rows = metric_rows if metric_rows is not None else [
            fixture.metric_row(day, 'C1', 101, 399, 100),
            fixture.metric_row(day, 'C2', 201, 400, 100),
            fixture.metric_row(day, 'C2', 202, 450, 100)]
        rule = rule or fixture.rules(
            drama={'sort': {'field': 'spend', 'direction': 'asc'}},
            material=material_rule or {'spend': {'min': 400}})
        outcomes, instances = [], []
        for cls in (TwoStageSelector, service.TwoStageSelector):
            item = cls(copy.deepcopy(sources), fixture.MetricWindowRepository(fixture.FakeMetricStore(metric_rows)),
                       copy.deepcopy(history or fixture.FakePublishedHistory()), copy.deepcopy(store or Store()),
                       material_validator=copy.deepcopy(validator or fixture.FakeValidator()))
            instances.append(item)
            try:
                selected = item.select_and_reserve(fixture.request(rule))
                outcomes.append((selected.reservation, selected.metric_dates, selected.idempotent))
            except Exception as exc:
                outcomes.append((type(exc), getattr(exc, 'code', None)))
        self.assertEqual(outcomes[0], outcomes[1])
        return outcomes, instances

    def test_same_reserved_winner_and_order_with_empty_drama_queries_removed(self):
        outcomes, (old, new) = self.compare()
        self.assertEqual(outcomes[1][0]['material_id'], '202')
        self.assertEqual(len(old.source.material_calls), 50)
        self.assertEqual(new.source.material_calls, [('C2', 'en')])

    def test_strict_validation_still_falls_through_to_next_material(self):
        outcomes, _ = self.compare(validator=fixture.FakeValidator(rejected=['202']))
        self.assertEqual(outcomes[1][0]['material_id'], '201')

    def test_fresh_history_and_reservation_conflicts_remain_authoritative(self):
        for mode in ('history', 'race'):
            store = Store(); history = fixture.FakePublishedHistory()
            if mode == 'history': history.seen_after_calls = (2, '202')
            else: store.conflict_once = {'202'}
            outcomes, _ = self.compare(store=store, history=history)
            self.assertEqual(outcomes[1][0]['material_id'], '201')

    def test_final_blacklist_recheck_is_not_cached(self):
        source = fixture.FakeSource([fixture.drama('C1'), fixture.drama('C2')],
            {'C1': [fixture.material(101, 'C1')], 'C2': [fixture.material(201, 'C2')]},
            [fixture.blacklist(), fixture.blacklist(materials=['C2'])])
        outcomes, instances = self.compare(sources=source)
        self.assertEqual(outcomes[1][0], NoEligibleMaterial)
        self.assertEqual(instances[1].source.blacklist_calls, 2)

    def test_zero_metric_candidate_is_preserved_for_new_drama_rules(self):
        outcomes, (old, new) = self.compare(material_rule={'spend': {'min': 0}}, metric_rows=[])
        self.assertEqual(outcomes[1][0]['material_id'], '101')
        self.assertEqual(old.source.material_calls, new.source.material_calls)

    def test_frozen_existing_reservation_does_not_read_metrics(self):
        store = Store(); store.existing = {'id': 1, 'material_id': '101', 'status': 'reserved'}
        outcomes, instances = self.compare(store=store)
        self.assertTrue(outcomes[1][2])
        self.assertEqual(instances[1].source.material_calls, [])

    def test_account_cooldown_retained(self):
        store = Store(); store.cooldown = {'C2'}
        rule = fixture.rules(drama={'cooldown_days': 1}, material={'spend': {'min': 400}})
        outcomes, _ = self.compare(store=store, rule=rule)
        self.assertEqual(outcomes[1][0], NoEligibleMaterial)


if __name__ == '__main__': unittest.main()
