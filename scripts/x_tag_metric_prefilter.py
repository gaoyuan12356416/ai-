"""Avoid source scans that cannot pass the frozen paid or X income rules.

This adapter is installed only in the independent tag selection process. It
uses the selector's already-validated metric snapshot, never a separate cache
or a negative result from another account. Candidate order and final checks
remain owned by the existing selector.
"""
import copy
import json
import time


INCOME_SKIP = 'drama_without_eligible_x_material_revenue'


def _income_candidates(source, request, candidates, counts):
    """Resolve passing material IDs against today's catalog, never a post's old drama ID."""
    from features.x_auto_posts.repositories import _text, canonical_material_id
    from features.x_material_effects.selection import ACTIVE, matches

    snapshot = ACTIVE.get()
    if (not snapshot or not snapshot.get('legacy')
            or snapshot.get('channels', {}).get('material') != 'x'):
        return candidates
    bounds = request.rules.material.x_effect['revenue']
    started = time.monotonic()
    try:
        # Same (namespace, ID) and partial-income semantics as facts() + apply().
        # A positive minimum cannot pass on a material absent from this snapshot.
        ids = [canonical_material_id(mid)
               for (namespace, mid), row in snapshot['material'].items()
               if namespace == 'ads_custom_source' and matches(row, 'revenue', bounds)]
        stories = set()
        for offset in range(0, len(ids), 500):
            batch = ids[offset:offset + 500]
            sql = ("SELECT CAST(s.id AS CHAR) AS material_id, s.data_source_id AS content_id "
                   "FROM `%s`.ads_custom_source s WHERE s.id IN (%s)"
                   % (source.schema, ','.join(['%s'] * len(batch))))
            remaining = set(batch)
            for row in source._stream_select(sql, tuple(int(mid) for mid in batch)):
                remaining.remove(canonical_material_id(row['material_id']))
                stories.add(_text(row['content_id'], 'content_id', limit=128))
            if remaining:
                raise ValueError('incomplete_material_lookup')
    except Exception as exc:
        # A failed optional lookup must not turn into "no candidate".
        print(json.dumps({'selection_income_prefilter': {
            'task_id': request.task_id, 'fallback': type(exc).__name__}}), flush=True)
        return candidates
    kept = [d for d in candidates if d.content_id in stories]
    if len(candidates) > len(kept):
        counts[INCOME_SKIP] = len(candidates) - len(kept)
    print(json.dumps({'selection_income_prefilter': {
        'task_id': request.task_id, 'material_ids': len(ids), 'before': len(candidates),
        'after': len(kept), 'elapsed_seconds': round(time.monotonic() - started, 3),
    }}), flush=True)
    return kept


class CandidateSource:
    def __init__(self, original):
        self.original = original
        self.allowed_content_ids = None
        self.requested = self.skipped = 0
        self.ranking_skipped = 0

    def __getattr__(self, name):
        return getattr(self.original, name)

    def list_material_rows(self, **kwargs):
        self.requested += 1
        if (self.allowed_content_ids is not None
                and str(kwargs['content_id']) not in self.allowed_content_ids):
            self.skipped += 1
            return []
        return self.original.list_material_rows(**kwargs)


class MetricReader:
    def __init__(self, original, source, rule):
        self.original, self.source, self.rule = original, source, rule

    def __getattr__(self, name):
        return getattr(self.original, name)

    def load(self, **kwargs):
        # A missing/incomplete day raises here exactly as before. In particular,
        # it must not become an empty candidate set or a terminal no-material.
        snapshot = self.original.load(**kwargs)
        self.source.allowed_content_ids = {
            str(content_id) for (content_id, _), totals in snapshot.by_material.items()
            if self.rule.spend.contains(totals.spend)
            and self.rule.d0_roas.contains(totals.d0_roas)
        }
        return snapshot


def install(service):
    from features.material_products import MOBO_PRODUCTS
    from features.x_auto_posts.repositories import MetricTotals
    from features.x_auto_posts.selector import NoEligibleMaterial
    original_selector = service.TwoStageSelector

    class MetricPrefilterSelector(original_selector):
        def _rank_for_publication(self, request, candidates, rejection_counts):
            from features.social_material_effects.percentile import rules_enabled
            context = getattr(getattr(self, '_profile_context', None), 'value', None)
            # Revenue/profile weights are already frozen before this hook.
            # Candidate-dependent preparation and percentile denominators must
            # retain their complete original candidate set.
            if (isinstance(self.source, CandidateSource)
                    and self.source.allowed_content_ids is not None
                    and context and context.get('decision') is not None
                    and not hasattr(context['decision'], 'prepare')
                    and not rules_enabled(request.rules)):
                kept = [d for d in candidates if d.content_id in self.source.allowed_content_ids]
                self.source.ranking_skipped += len(candidates) - len(kept)
                candidates = kept
            rule = getattr(request.rules, 'material', None)
            revenue = getattr(rule, 'x_effect', {}).get('revenue')
            if (revenue and revenue.minimum is not None and revenue.minimum > 0
                    and rule.effect_channel == 'x'
                    and tuple(p.casefold() for p in request.rules.material_products) == ('dramawave',)
                    and not rules_enabled(request.rules)
                    and not request.release_anchor and not request.candidate_pool
                    and context and not context.get('hit') and context.get('decision') is not None
                    and not hasattr(context['decision'], 'prepare')):
                candidates = _income_candidates(self.source, request, candidates, rejection_counts)
            return super()._rank_for_publication(request, candidates, rejection_counts)

        def _select_with_effects(self, request, *, reserve):
            try:
                return self._with_paid_metrics(request, reserve=reserve)
            except NoEligibleMaterial as exc:
                if INCOME_SKIP in exc.rejection_counts:
                    exc.args = (str(exc).replace(INCOME_SKIP, '无符合 X 收入条件素材的剧目'),)
                raise

        def _with_paid_metrics(self, request, *, reserve):
            rule = request.rules.material
            empty = MetricTotals()
            # Without a positive paid-metric requirement, a material absent
            # from the snapshot can still pass. Keep the complete source scan.
            # Mobo uses a distinct metric/catalog adapter and stays unchanged.
            if (any(p.casefold() in MOBO_PRODUCTS
                    for p in request.rules.material_products)
                    or (rule.spend.contains(empty.spend)
                        and rule.d0_roas.contains(empty.d0_roas))):
                return super()._select_with_effects(request, reserve=reserve)
            scoped = copy.copy(self)
            scoped.source = CandidateSource(self.source)
            scoped.metrics = MetricReader(self.metrics, scoped.source, rule)
            started = time.monotonic()
            try:
                return super(MetricPrefilterSelector, scoped)._select_with_effects(
                    request, reserve=reserve)
            except NoEligibleMaterial as exc:
                skipped = scoped.source.skipped + scoped.source.ranking_skipped
                if skipped:
                    exc.rejection_counts['drama_without_eligible_material_metrics'] = skipped
                    exc.args = (str(exc) + '；按现有素材消耗/ROAS条件预筛，'
                                + str(skipped) + ' 部剧无达标素材',)
                raise
            finally:
                print(json.dumps({'selection_metric_prefilter': {
                    'task_id': request.task_id,
                    'source_requests': scoped.source.requested,
                    'source_reads_skipped': scoped.source.skipped,
                    'dramas_skipped_before_ranking': scoped.source.ranking_skipped,
                    'elapsed_seconds': round(time.monotonic() - started, 3),
                }}, ensure_ascii=False), flush=True)

    service.TwoStageSelector = MetricPrefilterSelector
