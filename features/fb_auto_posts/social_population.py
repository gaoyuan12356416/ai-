"""Drama percentile population, before any material eligibility or Page checks."""
from .languages import page_language
from .metrics import MetricTotals
from .repositories import MaterialRepository


PAGE_SIZE = 1000


def _drama_rows(mysql, config, after, end, select, content_ids):
    """Keep the broker's base-table SQL dialect and bounded result size."""
    types = [str(v) for v in config['drama_rule'].get('resource_type_v2') or []]
    type_sql = (' AND CAST(d.resource_type_v2 AS CHAR) IN (' + ','.join('%s' for _ in types) + ')') if types else ''
    for start in range(0, len(content_ids), PAGE_SIZE):
        content_batch = content_ids[start:start + PAGE_SIZE]
        # Aggregate on the app/content index first, without repeatedly scanning
        # the metadata for every candidate row.
        picked = select(f"""
            SELECT d.content_id,MAX(d.id) id
              FROM `{mysql.schema}`.ads_drama_info d FORCE INDEX(ac)
             WHERE d.app_id=%s AND d.release_status=1
               AND d.deploy_time>%s AND d.deploy_time<=%s{type_sql}
               AND d.content_id IN ({','.join('%s' for _ in content_batch)})
             GROUP BY d.content_id
        """, (str(config['app_id']), after, end, *types,
              *content_batch))
        if not picked:
            continue
        ids = [int(row['id']) for row in picked]
        rows = select(f"""
            SELECT d.id,TRIM(d.content_id) content_id,LOWER(TRIM(d.language)) language
              FROM `{mysql.schema}`.ads_drama_info d
             WHERE d.id IN ({','.join('%s' for _ in ids)})
               AND TRIM(COALESCE(d.content_id,''))<>''
               AND NOT EXISTS (SELECT 1 FROM `{mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                                WHERE b.is_delete=0 AND b.type=1 AND b.content_id=d.content_id)
               AND NOT EXISTS (SELECT 1 FROM `{mysql.schema}`.ads_drama_info other FORCE INDEX(ac)
                                JOIN `{mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                                  ON b.is_delete=0 AND b.type=0 AND b.content_id=other.series_code
                               WHERE other.content_id=d.content_id AND other.app_id=d.app_id)
        """, tuple(ids))
        yield from rows


def drama_populations(mysql, config, metrics, socials, after, end, *, select=None):
    # The latest eligible metadata row is the same canonical drama used by the
    # existing material paths. Product ownership and blacklist stay app-scoped.
    # Unknown values never participate in a percentile. Start with the same
    # pinned, known-metric population rather than all 200k+ catalog dramas.
    # No candidate, material, Page, cooldown or top-N limit is applied here.
    metric = config['drama_rule']['social_top_percent']['metric']
    content_ids = sorted({cid for social in socials.values()
        for catalog,cid in social.rules['drama'][0]
        if catalog == social.catalog and social.matches('drama',cid)
        and social.percentile_value('drama',cid,metric) is not None})
    rows = _drama_rows(mysql, config, after, end, select or mysql.select, content_ids)
    result = {lang:set() for lang in socials}
    zero, rule = MetricTotals(), config['drama_rule']
    for row in rows:
        lang, cid = page_language(row.get('language')), str(row['content_id']).strip()
        if lang not in socials:
            continue
        totals = metrics.by_drama.get(cid, zero)
        if (all(MaterialRepository._in_range(getattr(totals, k), rule[k+'_min'], rule[k+'_max'])
                for k in ('spend','roas')) and socials[lang].matches('drama', cid)):
            result[lang].add(cid)
    return result
