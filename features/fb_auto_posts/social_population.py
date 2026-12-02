"""Drama percentile population, before any material eligibility or Page checks."""
from .languages import page_language
from .metrics import MetricTotals
from .repositories import MaterialRepository


PAGE_SIZE = 1000


def _drama_rows(mysql, config, after, end, select):
    """Keep the broker's base-table SQL dialect and bounded result size."""
    types = [str(v) for v in config['drama_rule'].get('resource_type_v2') or []]
    type_sql = (' AND CAST(d.resource_type_v2 AS CHAR) IN (' + ','.join('%s' for _ in types) + ')') if types else ''
    cursor = None
    while True:
        cursor_sql = ' AND d.content_id>%s' if cursor is not None else ''
        # Aggregate on the app/content index first, without repeatedly scanning
        # the metadata for every candidate row.
        picked = select(f"""
            SELECT d.content_id,MAX(d.id) id
              FROM `{mysql.schema}`.ads_drama_info d FORCE INDEX(ac)
             WHERE d.app_id=%s AND d.release_status=1
               AND d.deploy_time>%s AND d.deploy_time<=%s{type_sql}{cursor_sql}
             GROUP BY d.content_id ORDER BY d.content_id LIMIT %s
        """, (str(config['app_id']), after, end, *types,
              *((cursor,) if cursor is not None else ()), PAGE_SIZE))
        if not picked:
            return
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
        if len(picked) < PAGE_SIZE:
            return
        cursor = picked[-1]['content_id']


def drama_populations(mysql, config, metrics, socials, after, end, *, select=None):
    # The latest eligible metadata row is the same canonical drama used by the
    # existing material paths. Product ownership and blacklist stay app-scoped.
    rows = _drama_rows(mysql, config, after, end, select or mysql.select)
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
