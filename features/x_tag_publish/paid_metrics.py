"""Paid material effects for the independent Mobo social catalog namespace."""
from dataclasses import dataclass
import re

from features.x_auto_posts.repositories import (
    MetricTotals, MetricWindowSnapshot, SourceDataError, decimal_value, normalize_metric_date,
)


@dataclass(frozen=True)
class MissingTotals:
    # A successful scoped read with no matching row is not a measured zero.
    spend: None = None
    af_revenue0: None = None
    d0_roas: None = None


class PaidWindow:
    def __init__(self, dates, products, by_drama, by_material):
        self.metric_dates, self.products = dates, products
        self.by_drama, self.by_material = by_drama, by_material

    def drama(self, content_id):
        return self.by_drama.get(str(content_id), MissingTotals())

    def material(self, content_id, material_id):
        return self.by_material.get((str(content_id), str(material_id)), MissingTotals())


class CatalogWindow:
    def __init__(self, original, moboreels):
        self.original, self.moboreels = original, moboreels

    def __getattr__(self, name):
        return getattr(self.original, name)


def totals(snapshot, catalog, content_id, material_id=None):
    if catalog == 'moboreels':
        scoped = getattr(snapshot, 'moboreels', None)
        # Other independently deployed adapters retain their existing contract.
        if scoped is None:
            return MetricTotals()
    else:
        scoped = snapshot
    return scoped.drama(content_id) if material_id is None else scoped.material(content_id, material_id)


def load(source, *, platform, metric_dates, content_ids):
    from features.moboreels_hit import institution_id
    dates = tuple(dict.fromkeys(normalize_metric_date(day) for day in metric_dates))
    products = tuple(source.mobo_products)
    ids = tuple(sorted(set(str(cid) for cid in content_ids) & source.mobo_ids))
    by_drama, by_material = {}, {}
    if not ids:
        return PaidWindow(dates, products, by_drama, by_material)
    # The day/product index limits work independently of catalog size. EXISTS
    # scopes membership without multiplying spend if provider rows repeat.
    sql = f'''SELECT /*+ MAX_EXECUTION_TIME(8000) */
        TRIM(i.data_source_id) content_id, TRIM(i.resource_id) material_id,
        SUM(i.spend) spend, SUM(i.af_revenue0) af_revenue0
        FROM `{source.schema}`.ads_custom_source_insight i FORCE INDEX(pss)
        WHERE i.product IN ({','.join('%s' for _ in products)})
        AND i.platform=%s AND i.dt IN ({','.join('%s' for _ in dates)})
        AND i.data_source=6 AND i.source_type=3
        AND i.data_source_id IN ({','.join('%s' for _ in ids)})
        AND EXISTS (SELECT 1 FROM ads_ai.cdreader_koc_drama d
            WHERE d.institution_user_id=%s AND d.project_type=2 AND d.is_show=1
            AND d.story_id=i.data_source_id)
        GROUP BY TRIM(i.data_source_id),TRIM(i.resource_id)'''
    rows = source.original._stream_select(sql, (*products, int(platform), *dates, *ids, institution_id()))
    for row in rows:
        cid, mid = str(row.get('content_id') or '').strip(), str(row.get('material_id') or '').strip()
        if cid not in ids:
            raise SourceDataError('x_mobo_metric_scope_invalid', 'Mobo effect row is outside the selected catalog')
        spend, revenue = decimal_value(row.get('spend'), 'spend'), decimal_value(row.get('af_revenue0'), 'af_revenue0')
        by_drama[cid] = by_drama.get(cid, MetricTotals()).plus(spend, revenue)
        # All source rows contribute to the drama total. Only canonical source
        # material IDs can supply a selectable material's own metric.
        if re.fullmatch(r'[1-9][0-9]*', mid):
            key = (cid, mid)
            by_material[key] = by_material.get(key, MetricTotals()).plus(spend, revenue)
    return PaidWindow(dates, products, by_drama, by_material)


def audit(request, window):
    return dict(policy_version='mobo-paid-effects-v1', selection_mode='paid_metric_priority',
                catalog='moboreels', metric_source='ads_custom_source_insight',
                products=list(window.products), metric_dates=list(window.metric_dates),
                drama_sort=dict(field=request.rules.drama.sort.field, direction=request.rules.drama.sort.direction),
                material_sort=dict(field=request.rules.material.sort.field, direction=request.rules.material.sort.direction),
                profile_applied=False)
