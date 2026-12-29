"""X side of the scoped clip contract. Input is the verified, server-owned order only."""
from dataclasses import replace
from decimal import Decimal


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
    from features.x_auto_posts.selector import NoEligibleMaterial, DecimalRange
    from features.dw_clip_pool import PRODUCT
    rules = replace(request.rules,material_products=(PRODUCT,))
    if 'clip_targets' in pool:
        item = pool['clip_targets'].get(str(request.account_id))
        if not item or canonical_language(request.language) != item['language']:
            raise NoEligibleMaterial({'clip_channel_changed':1})
        amounts = MetricTotals(Decimal(item['spend']),Decimal(item['d0']))
        if not rules.material.spend.contains(amounts.spend) or not rules.material.d0_roas.contains(amounts.d0_roas):
            raise NoEligibleMaterial({'clip_parent_metrics':1})
        # These two constraints were applied above. Keep native duration, material,
        # blacklist, cooldown, reuse, account and media validation on the actual cut.
        rules = replace(rules,material=replace(rules.material,spend=DecimalRange(),d0_roas=DecimalRange()))
    return replace(request,rules=rules)


def narrow(pool, request, rows, field):
    if not pool or 'clip_targets' not in pool:
        return rows
    item = pool['clip_targets'].get(str(request.account_id))
    return [r for r in rows if item and str(getattr(r,field))==item[field]]
