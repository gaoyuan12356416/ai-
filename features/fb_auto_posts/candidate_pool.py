"""Submit one frozen candidate pool through the ordinary Page planner."""
import json
import re
from features import publish_candidate_pool as pools
from features.material_products import selected
from features.hit_drama_target import resolve_target
from .core import StoreError
from .hit_material import _gates
from .hit_drama import receipt


def require_existing_legacy(runtime, template_id, actor, payload):
    """Old cached dialogs may recover receipts, but cannot split new submissions."""
    kind = 'hit-drama' if 'drama_id' in payload else 'hit-material'
    slot = 'manual:' + kind + ':' + str(payload.get('operation_id', ''))
    with runtime.store.connect() as conn:
        runtime.store._template_row(conn, template_id, actor)
        row = conn.execute('SELECT id FROM fb_auto_run WHERE template_id=? AND slot_key=?', (template_id, slot)).fetchone()
    if not row:
        raise StoreError('candidate_pool_required', '发布方式已更新，请刷新页面后将全部 ID 作为一个候选池提交', 409)


def publish(runtime, template_id, actor, payload):
    if set(payload) != {'expected_version', 'candidate_pool', 'operation_id'}:
        raise StoreError('invalid_request', '候选池发布请求字段无效', 400)
    try:
        pool = pools.normalize(payload['candidate_pool'])
        if isinstance(payload['expected_version'], bool) or not re.fullmatch(r'[1-9][0-9]{0,8}', str(payload['expected_version'])):
            raise ValueError('模板版本无效')
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,70}', str(payload['operation_id'])):
            raise ValueError('操作标识无效')
    except ValueError as exc:
        raise StoreError('invalid_request', str(exc), 400) from None
    request = dict(payload, expected_version=int(payload['expected_version']), candidate_pool=pool)
    slot = 'manual:candidate-pool:' + request['operation_id']
    with runtime.store.connect() as conn:
        template = dict(runtime.store._template_row(conn, template_id, actor))
        existing = receipt(conn, template_id, slot, request)
        if existing:
            return existing
    _gates(runtime)
    if template['current_version'] != request['expected_version']:
        raise StoreError('fb_auto_version_conflict', '模板版本已变化，请刷新后重试', 409)
    config = json.loads(template['config_json'])
    mysql = runtime.materials.mysql
    from features.fb_video_publish.moboreels import contains
    is_mobo = contains(config.get('message_template'))
    def resolve_one(item):
        if is_mobo:
            from features.moboreels_hit import resolve
            return resolve(mysql.select, mysql.schema, item)
        return resolve_target(mysql.select, mysql.schema, config['app_id'], item)
    try:
        frozen = pools.resolve(pool, resolve_one, mysql.select, mysql.schema, selected(config))
    except ValueError as exc:
        raise StoreError('candidate_pool_invalid', str(exc), 409) from None
    catalog = 'moboreels' if is_mobo else 'dramawave'
    target = dict(pool_policy=pools.POLICY, candidate_pool=frozen, request=request,
                  catalog=catalog, content_ids=pools.allowed_content(frozen, catalog=catalog),
                  languages=sorted({lang for t in frozen['targets'] for lang in t.get('languages', [])}))
    if pool['kind'] == 'material':
        target['material_ids'] = pool['ids']
    result = runtime.store.create_run(template_id, slot, 'manual', actor, runtime.pages, runtime.materials,
        expected_template_version=request['expected_version'], hit_drama=target,
        max_publishable_pages=runtime.max_publishable_pages,
        max_jobs_per_slot=runtime.max_jobs_per_slot, max_daily_jobs=runtime.max_daily_jobs)
    with runtime.store.connect() as conn:
        saved = receipt(conn, template_id, slot, request)
    return dict(saved, idempotent=bool(result.get('idempotent')))
