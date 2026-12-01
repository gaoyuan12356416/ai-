"""Freeze a submitted pool once, then create one template task per account."""
import hashlib
import re
from features import publish_candidate_pool as pools
from features.material_products import selected
from features.x_auto_posts.service import AutoPostServiceError, _actor, _blacklist_dict
from features.x_auto_posts.repositories import BEIJING_TZ
from features.x_auto_posts.validation import profile_model


def resolve_pool(pool, source, config):
    """Skip candidate-local mapping failures; source outages still fail the attempt."""
    from .hit_drama import resolve
    products = selected(config)
    if pool['kind'] != 'drama':
        return pools.resolve(pool, None, source._stream_select, source.schema, products)
    resolved, skipped = {}, []
    for value in pool['ids']:
        try:
            resolved[value] = resolve(source, dict(id_type=pool['id_type'], drama_id=value), config)
        except AutoPostServiceError as exc:
            if exc.code != 'hit_drama_not_found':
                raise
            skipped.append(dict(id=value, reason=str(exc)))
    if not resolved:
        details = '；'.join(item['id'] + '（' + item['reason'] + '）' for item in skipped)
        raise AutoPostServiceError('candidate_pool_invalid',
                                   '全部剧 ID 均无法匹配，未创建发布任务。已跳过：' + details, 409)
    # Reuse the shared pool limits, preserving the exact original input for audit.
    frozen = pools.resolve(dict(pool, ids=list(resolved)),
        lambda item: resolved[item['drama_id']], source._stream_select, source.schema, products)
    return dict(frozen, pool=pool, skipped_candidates=skipped)


def publish(service, template_id, raw):
    payload = dict(raw)
    actor = _actor(payload)
    if set(payload) != {'expected_version', 'candidate_pool', 'idempotency_key', 'confirmed'} or payload.get('confirmed') is not True:
        raise AutoPostServiceError('invalid_request', '候选池发布请求无效', 400)
    try:
        pool = pools.normalize(payload['candidate_pool'])
        if isinstance(payload['expected_version'], bool) or not re.fullmatch(r'[1-9][0-9]{0,8}', str(payload['expected_version'])):
            raise ValueError('模板版本无效')
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,70}', str(payload['idempotency_key'])):
            raise ValueError('操作标识无效')
    except ValueError as exc:
        raise AutoPostServiceError('invalid_request', str(exc), 400) from None
    request = dict(payload, expected_version=int(payload['expected_version']), candidate_pool=pool)
    key = 'x-tag:candidate-pool:v1:' + hashlib.sha256(request['idempotency_key'].encode()).hexdigest()[:32]
    with service._run_create_lock:
        run = service.store.get_run_by_key(key)
        created = run is None
        if run is not None:
            frozen = run.blacklist_snapshot.get(pools.MARKER, {})
            if run.template_id != int(template_id) or frozen.get('request') != request:
                raise AutoPostServiceError('candidate_pool_operation_conflict', '操作标识已用于其他候选池或模板', 409)
            template = service.store.get_template(template_id, version=run.template_version)
        else:
            if not service.executor.gates.is_open:
                raise AutoPostServiceError('x_auto_live_gates_closed', 'X 自动发布总开关关闭', 409)
            template = service.store.get_template(template_id)
            if template.version != request['expected_version']:
                raise AutoPostServiceError('x_auto_template_version_conflict', '模板版本已变化，请刷新重试', 409)
            source = service.selector.source
            try:
                frozen = resolve_pool(pool, source, template.config)
            except ValueError as exc:
                raise AutoPostServiceError('candidate_pool_invalid', str(exc), 409) from None
            frozen.update(request=request, account_ids=list(dict.fromkeys(str(a) for a in template.config['account_ids'])))
            from .material_catalog import CatalogSource
            catalog_source = CatalogSource(source, selected(template.config))
            now = service._now()
            discover = getattr(service.selector, 'upcoming_plan', None)
            plan = discover(template.config, now) if discover else None
            if plan is not None and 'stories' in plan:
                allowed = set(pools.allowed_content(frozen, catalog='moboreels'))
                plan = dict(plan, stories={key: value for key, value in plan['stories'].items() if key in allowed})
            run = service.store.create_run(run_key=key, template_id=template.id, template_version=template.version,
                **({'mobo_upcoming': plan} if plan is not None else {}),
                trigger_type='manual', scheduled_at_utc=now, shanghai_date=now.astimezone(BEIJING_TZ).date().isoformat(),
                publish_time=now.astimezone(BEIJING_TZ).strftime('%H:%M'), actor=actor,
                blacklist_snapshot={**_blacklist_dict(catalog_source.blacklist_snapshot()),
                                    pools.MARKER: frozen, 'profile_model': profile_model(template.config)})
        service._run_tasks(run, dict(template.config, account_ids=frozen['account_ids']))
    service._kick()
    return dict(ok=True, run_id=run.id, created=created, idempotent=not created,
                policy=pools.POLICY, requested_candidates=len(pool['ids']),
                skipped_candidates=frozen.get('skipped_candidates', []),
                target_channels=len(frozen['account_ids']))
