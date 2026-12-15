"""Avoid source scans that cannot pass the frozen paid-material rules.

This adapter is installed only in the independent tag selection process. It
uses the selector's already-validated metric snapshot, never a separate cache
or a negative result from another account. Candidate order and final checks
remain owned by the existing selector.
"""
import copy
import json
import time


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
            return super()._rank_for_publication(request, candidates, rejection_counts)

        def _select_with_effects(self, request, *, reserve):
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
