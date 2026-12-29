"""X side of the scoped clip contract. Input is the verified, server-owned order only."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from decimal import Decimal


_scoped = ContextVar('verified_clip', default=None)


@contextmanager
def commissioned(snapshot,account_id):
    pool = snapshot.get('candidate_pool') or {}
    targets = pool.get('clip_targets') if pool.get('dw_recut') else None
    token = _scoped.set(targets.get(str(account_id)) if targets else None)
    try:
        yield
    finally:
        _scoped.reset(token)


def accepts_product(product,default,mid,cid,lang):
    target = _scoped.get()
    if not target:
        return product == default
    from features.dw_clip_pool import PRODUCT
    from features.x_auto_posts.repositories import canonical_language
    return (product == PRODUCT and str(mid) == target['material_id']
            and cid == target['content_id'] and canonical_language(lang) == target['language'])


def assignments(pairs, config):
    if all(len(p)==2 for p in pairs):
        return {}
    allowed = set(map(str,config['account_ids']))
    cap = int(config.get('batch_material_account_limit',1))
    mapping = {}
    for mid,cid,proof in pairs:
        ids = proof['accounts']
        if (not 0 < len(ids) <= cap or not str(proof['mid']).isdigit()
                or not proof['language'] or proof['mid']==mid):
            raise ValueError('二剪入库素材或频道上限不匹配')
        for aid in ids:
            if aid not in allowed or aid in mapping:
                raise ValueError('二剪频道超出模板范围或重复')
            mapping[aid] = dict(proof,accounts=[aid],material_id=mid,content_id=cid)
    return mapping


def restrict(request, pool):
    """Recheck historical filters using the approved mother, never the new ID's empty spend."""
    from features.x_auto_posts.repositories import MetricTotals, canonical_language
    from features.x_auto_posts.selector import NoEligibleMaterial, DecimalRange, SortRule
    from features.dw_clip_pool import PRODUCT
    rules = replace(request.rules,material_products=(PRODUCT,))
    if 'clip_targets' in pool:
        item = pool['clip_targets'].get(str(request.account_id))
        if not item or canonical_language(request.language) != item['language']:
            raise NoEligibleMaterial({'clip_channel_changed':1})
        amounts = MetricTotals(Decimal(item['spend']),Decimal(item['d0']))
        if not rules.material.spend.contains(amounts.spend) or not rules.material.d0_roas.contains(amounts.d0_roas):
            raise NoEligibleMaterial({'clip_parent_metrics':1})
        income = rules.material.x_effect.get('revenue')
        if income is not None and not income.contains(Decimal(item['revenue'])):
            raise NoEligibleMaterial({'clip_parent_income':1})
        # Parent-length edits carry their own duration policy in the signed-off
        # order. Ordinary posts and older commissions retain the template minimum.
        if pool.get('dw_recut') and item.get('edit_mode') == 'parent_v1':
            duration = replace(rules.material.duration_seconds, minimum=None)
            rules = replace(rules, material=replace(rules.material, duration_seconds=duration))
        # Only this verified commission carries the parent's performance. A new
        # 3214 cut has no historical observations. Retain all media and reuse gates.
        rules = replace(rules,
            drama=replace(rules.drama,sort=SortRule(),x_effect={},social_top_percent=None),
            material=replace(rules.material,spend=DecimalRange(),d0_roas=DecimalRange(),
                             sort=SortRule(),x_effect={},social_top_percent=None))
    return replace(request,rules=rules)


def narrow(pool, request, rows, field):
    if not pool or 'clip_targets' not in pool:
        return rows
    item = pool['clip_targets'].get(str(request.account_id))
    return [r for r in rows if item and str(getattr(r,field))==item[field]]
