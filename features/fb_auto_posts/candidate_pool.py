"""Submit one frozen candidate pool through the ordinary Page planner."""
import json
import logging
import re
from features import publish_candidate_pool as pools
from features.material_products import selected
from features.hit_drama_target import resolve_target
from .client import safe_message
from .core import ActorScope, StoreError, utc_iso
from .repositories import RepositoryError
from .validation import ValidationError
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
        if not isinstance(payload['operation_id'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,70}', payload['operation_id']):
            raise ValueError('操作标识无效')
    except ValueError as exc:
        raise StoreError('invalid_request', str(exc), 400) from None
    request = dict(payload, expected_version=int(payload['expected_version']), candidate_pool=pool)
    slot = 'manual:candidate-pool:' + request['operation_id']
    store = runtime.store
    # Only local, transactional work belongs on the HTTP path. The unique slot
    # covers retries before selection, after a lost response and after a restart.
    with store._lock, store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        template = store._template_row(conn, template_id, actor)
        plan = conn.execute('''SELECT d.id,d.status,d.candidate_json,r.id run_id
            FROM fb_auto_due_slot d LEFT JOIN fb_auto_run r
            ON r.template_id=d.template_id AND r.slot_key=d.slot_key
            WHERE d.template_id=? AND d.slot_key=?''', (template_id, slot)).fetchone()
        if plan:
            if json.loads(plan['candidate_json'])['request'] != request:
                raise StoreError('candidate_pool_operation_conflict', '本次编号已用于其他候选池或模板版本', 409)
            return dict(ok=True, due_slot_id=plan['id'], operation_id=request['operation_id'],
                        status=plan['status'], run_id=plan['run_id'], idempotent=True)
        # Previously synchronous requests have a run but no due slot.
        existing = receipt(conn, template_id, slot, request)
        if existing:
            return dict(existing, operation_id=request['operation_id'])
        _gates(runtime)
        if template['current_version'] != request['expected_version']:
            raise StoreError('fb_auto_version_conflict', '模板版本已变化，请刷新后重试', 409)
        now = utc_iso(store.now_fn())
        frozen = json.dumps(dict(request=request, actor=vars(actor)), ensure_ascii=False)
        plan_id = conn.execute('''INSERT INTO fb_auto_due_slot
            (template_id,template_version,slot_key,planned_publish_at_utc,status,trigger_type,
             created_at_utc,updated_at_utc,candidate_json)
            VALUES(?,?,?,?,'pending','manual',?,?,?)''',
            (template_id, request['expected_version'], slot, now, now, now, frozen)).lastrowid
    return dict(ok=True, due_slot_id=plan_id, operation_id=request['operation_id'],
                status='pending', run_id=None, idempotent=False)


def plan(runtime, due):
    """Resolve the submitted IDs only on the leased planner, using the accepted version."""
    data = json.loads(due['candidate_json'])
    actor = ActorScope.from_payload(data['actor'])
    request = data['request']
    pool = request['candidate_pool']
    template_id, slot = due['template_id'], due['slot_key']
    if (due['trigger_type'] != 'manual' or slot != 'manual:candidate-pool:' + request['operation_id']
            or request['expected_version'] != due['template_version']):
        raise StoreError('candidate_pool_operation_conflict', '候选池与原计划不一致', 409)
    with runtime.store.connect() as conn:
        runtime.store._template_row(conn, template_id, actor)
        # A previous worker may have committed the run just before losing its lease.
        existing = receipt(conn, template_id, slot, request)
        if existing:
            return existing
        row = conn.execute('SELECT config_json FROM fb_auto_template_version WHERE template_id=? AND version=?',
                           (template_id, due['template_version'])).fetchone()
        if not row:
            raise StoreError('fb_auto_due_slot_template_changed', '冻结模板版本不存在', 409)
        config = json.loads(row[0])
    _gates(runtime)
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
    return runtime.store.create_run(template_id, slot, 'manual', actor, runtime.pages, runtime.materials,
        expected_template_version=due['template_version'], hit_drama=target,
        expected_due_id=due['id'],
        expected_due_lease_owner=due['lease_owner'], expected_due_lease_expires_at_utc=due['lease_expires_at_utc'],
        max_publishable_pages=runtime.max_publishable_pages,
        max_jobs_per_slot=runtime.max_jobs_per_slot, max_daily_jobs=runtime.max_daily_jobs)


def process(runtime, due):
    """Keep invalid pools visible as failed plans. A single rejection must not stop the lane."""
    lease = dict(expected_lease_owner=due['lease_owner'],
                 expected_lease_expires_at_utc=due['lease_expires_at_utc'])
    plan_id = due['id']
    try:
        result = plan(runtime, due)
    except (StoreError, RepositoryError, ValidationError) as exc:
        if exc.code in {'fb_auto_metric_window_not_ready', 'fb_social_revenue_window_not_ready',
                        'fb_auto_catalog_refresh_pending', 'fb_auto_page_language_changed',
                        'fb_auto_due_slot_lease_superseded', 'fb_auto_candidate_reservations_changed',
                        'fb_auto_live_gate_closed', 'fb_auto_prebuild_gate_closed'} or exc.status >= 500:
            runtime.store.defer_due_slot(plan_id, exc.code, **lease)
            return dict(ok=False, status='deferred', due_slot_id=plan_id, error=exc.code)
        code, message = exc.code, safe_message(exc)
    except Exception as exc:
        logging.error('FB candidate plan %s failed (%s)', plan_id, type(exc).__name__)
        code, message = 'fb_auto_candidate_plan_failed', '后台筛选异常，请核对本次计划记录'
    else:
        runtime.store.complete_due_slot(plan_id, run_id=result['run_id'], **lease)
        return dict(ok=True, due_slot_id=plan_id, run_id=result['run_id'], status='prepared')
    runtime.store.complete_due_slot(plan_id, error_code=code, error_message=message, **lease)
    return dict(ok=False, status='failed', due_slot_id=plan_id, error=code)
