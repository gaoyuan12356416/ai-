"""Extend the existing two-stage selector only inside the isolated runtime."""
import os
import threading
from dataclasses import replace

from features.x_auto_posts.selector import MoboUpcomingWait, NoEligibleMaterial, TwoStageSelector
from features.x_auto_posts.x_sidecar import XPostAutoBridgeClient
from .policy import Decision, ranked_dramas, language


def fill_requested_durations(rows, *, deadline=None):
    """Only selected, scoped IDs may request a bounded video metadata probe."""
    from decimal import Decimal
    from time import monotonic
    from features.material_duration import missing, probe_once
    from features.x_posts.source_duration import probe_source_metadata_duration
    from features.x_posts.selector import normalize_material_url

    stop = monotonic() + 8 if deadline is None else deadline
    result = []
    for row in rows:
        if (getattr(row, 'material_type', None) == 2 and row.is_delete == 0
                and missing(row.video_duration) and monotonic() < stop):
            n = probe_once(row.material_id, row.media_url,
                           lambda url: probe_source_metadata_duration(normalize_material_url(url), deadline=stop))
            if n:
                row = replace(row, video_duration=Decimal(str(n)))
        result.append(row)
    return result


def fill_release_durations(request, drama, rows, context):
    """Bound MP4 range reads across all titles in this one live selection."""
    from time import monotonic
    from features.material_duration import missing
    from .release_coverage import NEW_ACCOUNT_TEMPLATE_ID
    if (not request.release_anchor or request.template_id != NEW_ACCOUNT_TEMPLATE_ID
            or drama.catalog != 'dramawave' or drama.deploy_time <= request.now.timestamp()):
        return rows
    result = list(rows)
    for index, row in enumerate(result):
        if (not missing(row.video_duration) or row.content_id != drama.content_id
                or row.product.casefold() != 'dramawave' or row.language != request.language
                or row.data_source != 6 or row.material_type != 2 or row.is_delete):
            continue
        stop = context.setdefault('duration_deadline', monotonic() + 5)
        if monotonic() >= stop:
            break
        result[index] = fill_requested_durations([row], deadline=stop)[0]
    return result


def _check_slot_error(exc):
    if getattr(exc, 'code', '') in ('x_mobo_upcoming_daily_full', 'x_mobo_upcoming_paused'):
        raise NoEligibleMaterial({exc.code: 1}) from None


class AuditStore:
    def __init__(self, store, context):
        self.store, self.context = store, context

    def __getattr__(self, key):
        return getattr(self.store, key)

    def reserve_material(self, **kwargs):
        context = getattr(self.context, 'value', None)
        if context:
            key = (str(kwargs['content_id']), context['language'])
            metadata = context['catalog'].get(key, {})
            audit = (dict(context['paid_order']) if context.get('paid_order') else
                     context['decision'].audit(metadata, fallback=context.get('fallback', '')))
            snapshot = dict(kwargs.get('selection_snapshot') or {})
            snapshot['tag_profile'] = audit
            if context.get('coverage'):
                snapshot['release_coverage'] = context['coverage']
            if context.get('upcoming') is not None:
                snapshot['mobo_upcoming'] = context['upcoming']
            if (context.get('hit') or {}).get('timing_policy'):
                from features.hit_publish import timing
                snapshot['hit_publish_timing'] = timing(context['hit']['release_times'], kwargs['content_id'], context['language'], context['now'])
            kwargs['selection_snapshot'] = snapshot
            context['selected_audit'] = audit
        try:
            return self.store.reserve_material(**kwargs)
        except Exception as exc:
            _check_slot_error(exc)
            raise


class ProfileSelector(TwoStageSelector):
    def release_inventory(self, config, day, blacklist):
        from .release_coverage import inventory
        return inventory(self.source, config, day, blacklist.material_data_source_ids)

    def upcoming_plan(self, config, now):
        from .material_catalog import upcoming_plan
        return upcoming_plan(self.source, config, now)

    def __init__(self, source, metrics, history, store, **kwargs):
        self._profile_context = threading.local()
        # Claimed selectors wrap the ledger; previews must remain unbound.
        self._run_store = store.store if hasattr(store, 'claim_token') else store
        # A preview must delegate to the preview store, never the live reservation store.
        super().__init__(source, metrics, history, AuditStore(store, self._profile_context), **kwargs)

    def _eligible_dramas(self, request, rows, metrics, rejection_counts):
        from .hit_drama import MARKER, match_reason
        if getattr(self.source, 'mobo_metric_error', None) is not None:
            rejected = sum(row.catalog == 'moboreels' for row in rows)
            rows = [row for row in rows if row.catalog != 'moboreels']
            rejection_counts['mobo_paid_metrics_unavailable'] = rejected
        get_run = getattr(self._run_store, 'get_run', None)
        frozen = get_run(request.run_id).blacklist_snapshot if callable(get_run) else {}
        pool = frozen.get('candidate_pool')
        if pool:
            from features.publish_candidate_pool import allows
            rows = [row for row in rows if allows(pool, row.content_id, request.language, getattr(row, 'catalog', 'dramawave'))]
        target = frozen.get('hit_material_publish') or frozen.get(MARKER)
        if target:
            if str(request.account_id) not in target['account_ids']:
                return []
            from features.hit_drama_target import content_ids
            allowed = set(content_ids(target['target'], request.language))
            if 'account_content_ids' in target:
                allowed.intersection_update(target['account_content_ids'].get(str(request.account_id), []))
            catalog = target['target'].get('catalog', 'dramawave')
            rows = [row for row in rows if row.content_id in allowed and getattr(row, 'catalog', 'dramawave') == catalog]
        candidates = super()._eligible_dramas(request, rows, metrics, rejection_counts)
        if (not target and getattr(metrics, 'moboreels', None) is not None
                and not getattr(self.source, 'has_dramawave', True)
                and request.rules.drama.sort.field in ('spend', 'd0_roas')):
            from .paid_metrics import audit
            context = dict(catalog={}, language=language(request.language), hit=None, now=request.now,
                           paid_order=audit(request, metrics.moboreels))
            if getattr(self.source, 'watching', False):
                context['upcoming'] = self.source.upcoming_summary()
            self._profile_context.value = context
            return candidates
        bridge = XPostAutoBridgeClient(os.environ['X_POST_AUTOMATION_INTERNAL_URL'],
                                      os.environ['X_POST_AUTO_INTERNAL_TOKEN'])
        account = dict(bridge.account_snapshot(request.account_id))
        # Real tasks freeze the operator's choice at creation. Previews have no task.
        get_task = getattr(self._run_store, 'get_task', None)
        if callable(get_task):
            task = get_task(request.task_id)
            account['selection_profile'] = task.account_snapshot.get('selection_profile') or {'mode': 'revenue', 'mode_version': 0, 'profile': {}}
        else:
            from features.x_growth_profile.store import publish_profile_context
            account['selection_profile'] = publish_profile_context(request.account_id, getattr(self, 'preview_profile_model', 'revenue'))
        decision = Decision(account, ['auto', request.template_id, request.template_version, request.run_id, request.task_id])
        context = dict(decision=decision, catalog={}, language=language(request.language), fallback='', hit=target, now=request.now)
        if getattr(self.source, 'watching', False):
            context['upcoming'] = self.source.upcoming_summary()
        self._profile_context.value = context
        from features.social_material_effects.percentile import rules_enabled
        if rules_enabled(request.rules):
            return candidates
        return self._rank_for_publication(request, candidates, rejection_counts)

    def _rank_for_publication(self, request, candidates, rejection_counts):
        from .hit_drama import match_reason
        context = self._profile_context.value
        if context.get('paid_order'):
            return candidates
        decision, target = context['decision'], context['hit']
        if target:
            from .policy import catalog_labels
            if target['target'].get('catalog') == 'moboreels':
                from features.moboreels_hit import classifications
                context['catalog'] = classifications(self.source._stream_select, [row.content_id for row in candidates])
            else:
                context['catalog'] = catalog_labels(self.source, candidates)
            # Exact-drama requests never use ordinary no-profile/rank fallback.
            return [drama for drama in candidates if not match_reason(decision,
                context['catalog'].get((drama.content_id, language(drama.language))))]
        ranked = ranked_dramas(self.source, candidates, context)
        if request.rules.drama.sort.field.startswith('x_'):
            from features.x_material_effects.selection import apply
            return apply(list(ranked), request.rules.drama, 'drama', rejection_counts)
        return ranked

    def _eligible_materials(self, request, drama, rows, blacklist, metrics, rejection_counts):
        get_run = getattr(self._run_store, 'get_run', None)
        frozen = get_run(request.run_id).blacklist_snapshot if callable(get_run) else {}
        pool = frozen.get('candidate_pool')
        if pool:
            from features.publish_candidate_pool import allows
            rows = [row for row in rows if allows(pool, drama.content_id, request.language, drama.catalog, row.material_id)]
        hit = frozen.get('hit_material_publish')
        if hit:
            selected = hit.get('assignments', {}).get(str(request.account_id), {}).get('material_id')
            rows = [row for row in rows if str(row.material_id) == selected]
        if (pool and pool.get('pool', {}).get('kind') == 'material') or hit:
            rows = fill_requested_durations(rows)
        elif request.release_anchor:
            rows = fill_release_durations(request, drama, rows, self._profile_context.value)
        return super()._eligible_materials(request, drama, rows, blacklist, metrics, rejection_counts)

    def _select(self, request, *, reserve):
        from .material_catalog import for_request
        selector = for_request(self, request)
        if selector is not self:
            return selector._select(request, reserve=reserve)
        try:
            from features.hit_publish import future_scope
            get_run = getattr(self._run_store, 'get_run', None)
            run = get_run(request.run_id) if callable(get_run) else None
            frozen = run.blacklist_snapshot if run is not None else {}
            from .release_coverage import applies, launch_anchor
            if applies(request, run, reserve):
                if not self._run_store.get_template(request.template_id).enabled:
                    raise NoEligibleMaterial({'x_dw_prelaunch_paused': 1})
                request = replace(request, release_anchor=launch_anchor(run))
            limit = frozen.get('batch_material_account_limit')
            pool = (frozen.get('candidate_pool') or {}).get('pool') or {}
            from features.x_auto_posts.drama_limit import automatic_selection
            # Scheduled and run-now templates share the same run ledger.
            # Legacy explicit assignments keep their original targets.
            if reserve and limit is not None and (
                automatic_selection(frozen) or pool.get('kind') == 'drama'
                or (pool.get('kind') == 'material' and limit > 1 and len(pool['ids']) > 1)
            ):
                usage = self._run_store.batch_material_usage(run.id, request.account_id)
                full = frozenset(mid for mid, used in usage.items() if used >= limit)
                request = replace(request, batch_full_material_ids=full, batch_material_usage=usage)
            elif limit is not None:
                full = self._run_store.batch_full_material_ids(run.id, request.account_id, limit)
                request = replace(request, batch_full_material_ids=full)
            if frozen.get('candidate_pool'):
                request = replace(request, candidate_pool=frozen['candidate_pool'])
            hit = frozen.get('hit_material_publish') or frozen.get('hit_drama_publish') or {}
            plan = frozen.get('mobo_upcoming') if callable(get_run) else request.preview_upcoming
            read_error = None
            if plan is not None and not hit and hasattr(self.source, 'assess_upcoming'):
                self.source.watching = True
                if reserve and self.store.get_task_reservation(request.task_id) is not None:
                    return super()._select(request, reserve=reserve)
                if getattr(run, 'trigger_type', None) == 'auto' and not self._run_store.get_template(request.template_id).enabled:
                    raise NoEligibleMaterial({'x_mobo_upcoming_paused': 1})
                from features.moboreels_upcoming import discover
                def recover_plan():
                    template = self._run_store.get_template(request.template_id, version=request.template_version) if run else None
                    return discover(self.source._stream_select, self.source.schema,
                                    request.rules.drama.launch_window_days, plan['scanned_at'],
                                    material_config=template.config if template else None)
                try:
                    if callable(get_run):
                        plan = self._run_store.mobo_upcoming_plan(request.run_id, recover_plan)
                    elif 'stories' not in plan:
                        plan = recover_plan()
                    if request.candidate_pool and 'stories' in plan:
                        from features.publish_candidate_pool import allowed_content
                        allowed_stories = set(allowed_content(request.candidate_pool, catalog='moboreels'))
                        plan = dict(plan, stories={key: value for key, value in plan['stories'].items() if key in allowed_stories})
                    self.source.assess_upcoming(plan, request)
                except Exception as exc:
                    if not self.source.has_dramawave:
                        raise
                    read_error = exc
            if frozen.get('hit_drama_publish'):
                # Override only this request, before source SQL and hard gates.
                request = replace(request, rules=replace(request.rules,
                    drama=replace(request.rules.drama, launch_window_days=0)))
            try:
                with future_scope(hit.get('release_times', {})):
                    result = super()._select(request, reserve=reserve)
            except NoEligibleMaterial as exc:
                if getattr(self.source, 'mobo_metric_error', None) is not None:
                    raise self.source.mobo_metric_error
                if 'x_mobo_upcoming_daily_full' in exc.rejection_counts or 'x_mobo_upcoming_paused' in exc.rejection_counts:
                    raise
                if read_error is not None:
                    raise read_error
                state = getattr(self.source, 'upcoming', None)
                from features.x_auto_posts.repositories import MetricTotals
                empty = MetricTotals()
                rules = (request.rules.drama, request.rules.material)
                if (state is not None and state.retry_at is not None
                        and all(rule.spend.contains(empty.spend) and rule.d0_roas.contains(empty.d0_roas)
                                for rule in rules)):
                    if state.ready and getattr(run, 'trigger_type', None) == 'auto':
                        try:
                            self._run_store.check_mobo_wait_capacity(request.task_id, request.now)
                        except Exception as slot_error:
                            _check_slot_error(slot_error)
                            raise
                    raise MoboUpcomingWait(self.source.upcoming_summary()) from None
                raise
            context = getattr(self._profile_context, 'value', None)
            if context and context.get('upcoming') is not None:
                result = replace(result, reservation=dict(result.reservation, upcoming=context['upcoming']))
            if context and context.get('selected_audit'):
                # Preview and execution responses include the same frozen explanation.
                result = replace(result, reservation=dict(result.reservation, tag_profile=context['selected_audit']))
            return result
        finally:
            self._profile_context.value = None
