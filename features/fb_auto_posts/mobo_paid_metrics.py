"""Scoped paid effects and strict paid ordering for the Mobo social catalog."""
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import cmp_to_key
import re

POLICY = 'fb-mobo-paid-effects-v1'
PRODUCTS = {'moboreels', 'moboshort'}


def priority(config):
    from features.fb_video_publish.moboreels import contains
    products = {str(p).casefold() for p in config.get('material_products', ())}
    return (contains(config.get('message_template')) and bool(products) and products <= PRODUCTS
            and not config.get('hit_drama_publish')
            and config.get('drama_rule', {}).get('sort_by', 'spend') in {'spend', 'roas'})


def requested(config):
    return priority(config) or any(config.get(level+'_rule', {}).get(metric+'_'+edge) is not None
        for level in ('drama','material') for metric in ('spend','roas') for edge in ('min','max'))


def dates_for(config, now):
    today = now.astimezone(timezone(timedelta(hours=8))).date()
    return tuple((today - timedelta(days=i)).isoformat()
                 for i in range(int(config.get('metric_window_days', 7)), 0, -1))


def amount(value):
    from .repositories import RepositoryError
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError()
        return result
    except (InvalidOperation, TypeError, ValueError):
        raise RepositoryError('fb_mobo_metric_invalid', 'Mobo素材效果数据无效', 503) from None


def load(mysql, config, ids, now, institution):
    from features.material_products import selected
    from .repositories import RepositoryError
    dates = dates_for(config, now)
    products = tuple(p for p in selected(config) if p.casefold() in PRODUCTS)
    ids = tuple(sorted(set(str(cid) for cid in ids)))
    dramas, materials = {}, {}
    if not ids or not products:
        return dates, dramas, materials
    rows = mysql.select(f'''SELECT /*+ MAX_EXECUTION_TIME(8000) */
        TRIM(i.data_source_id) content_id, TRIM(i.resource_id) material_id,
        SUM(i.spend) spend, SUM(i.af_revenue0) af_revenue0
        FROM `{mysql.schema}`.ads_custom_source_insight i FORCE INDEX(pss)
        WHERE i.product IN ({','.join('%s' for _ in products)})
        AND i.platform=%s AND i.dt IN ({','.join('%s' for _ in dates)})
        AND i.data_source=6 AND i.source_type=3
        AND i.data_source_id IN ({','.join('%s' for _ in ids)})
        AND EXISTS (SELECT 1 FROM ads_ai.cdreader_koc_drama d
            WHERE d.institution_user_id=%s AND d.project_type=2 AND d.is_show=1
            AND d.story_id=i.data_source_id)
        GROUP BY TRIM(i.data_source_id),TRIM(i.resource_id)''',
        (*products, int(config.get('metric_platform', 0)), *dates, *ids, institution))
    def add(target, key, spend, revenue):
        old = target.get(key, (Decimal(0), Decimal(0)))
        target[key] = (old[0] + spend, old[1] + revenue)
    for row in rows:
        cid, mid = str(row.get('content_id') or '').strip(), str(row.get('material_id') or '').strip()
        if cid not in ids:
            raise RepositoryError('fb_mobo_metric_scope_invalid', 'Mobo素材效果超出社媒剧库范围', 503)
        spend, revenue = amount(row.get('spend')), amount(row.get('af_revenue0'))
        add(dramas, cid, spend, revenue)
        if re.fullmatch(r'[1-9][0-9]*', mid):
            add(materials, (cid, mid), spend, revenue)
    return dates, dramas, materials


def metrics(pair):
    if pair is None:
        return None, None
    spend, revenue = pair
    return spend, (revenue / spend * Decimal(100) if spend else None)


def enrich(repo, config, candidates, now, institution):
    dates, dramas, materials = load(repo.mysql, config,
        [item.content_id for item in candidates], now, institution)
    result = []
    for item in candidates:
        ds, dr = metrics(dramas.get(item.content_id))
        ms, mr = metrics(materials.get((item.content_id, item.material_id)))
        values = {'drama_spend': ds, 'drama_roas': dr, 'material_spend': ms, 'material_roas': mr}
        if all(repo._in_range(values[level+'_'+metric], config.get(level+'_rule', {}).get(metric+'_min'),
                              config.get(level+'_rule', {}).get(metric+'_max'))
               for level in ('drama', 'material') for metric in ('spend', 'roas')):
            result.append(replace(item, **values))
    return dates, result


def rank(candidates, config, social):
    # Complete two-stage order, including a drama tie-break before material
    # ranking, so equally paid stories cannot interleave their materials.
    def compare(a, b):
        for level in ('drama', 'material'):
            rule = config.get(level+'_rule', {})
            if social.sorts(level):
                x, y = social.rank(level, a.content_id, a.material_id), social.rank(level, b.content_id, b.material_id)
                if x != y:
                    return -1 if x < y else 1
            else:
                field = level + ('_roas' if rule.get('sort_by') == 'roas' else '_spend')
                x, y = getattr(a, field), getattr(b, field)
                if x is None or y is None:
                    if x is not y:
                        return 1 if x is None else -1
                elif x != y:
                    order = -1 if x < y else 1
                    return -order if rule.get('sort_direction', 'desc') == 'desc' else order
            if level == 'drama' and a.content_id != b.content_id:
                return -1 if a.content_id < b.content_id else 1
        return (int(a.material_id) > int(b.material_id)) - (int(a.material_id) < int(b.material_id))
    return sorted(candidates, key=cmp_to_key(compare))


def choose(candidates, excluded, config):
    blocked = {str(mid) for mid in excluded}
    item = next((row for row in candidates if row.material_id not in blocked), None)
    audit = dict(policy_version=POLICY, selection_mode='paid_metric_priority', profile_applied=False,
                 metric_source='ads_custom_source_insight', products=list(config.get('material_products', ())),
                 metric_window_days=config.get('metric_window_days', 7))
    if item is not None:
        audit.update(selected_content_id=item.content_id, selected_material_id=item.material_id,
                     drama_spend=str(item.drama_spend) if item.drama_spend is not None else None,
                     material_spend=str(item.material_spend) if item.material_spend is not None else None)
    return item, dict(arm='control' if item else 'none', reason='paid_metric_order' if item else 'no_eligible_material',
                      tag_profile=audit)
