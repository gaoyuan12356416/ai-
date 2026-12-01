"""Drama percentile population, before any material eligibility or Page checks."""
from .languages import page_language
from .metrics import MetricTotals
from .repositories import MaterialRepository


def drama_populations(mysql, config, metrics, socials, after, end, *, select=None):
    types = [str(v) for v in config['drama_rule'].get('resource_type_v2') or []]
    type_sql = (' AND CAST(d0.resource_type_v2 AS CHAR) IN (' + ','.join('%s' for _ in types) + ')') if types else ''
    # The latest eligible metadata row is the same canonical drama used by the
    # existing material paths. Product ownership and blacklist stay app-scoped.
    rows = (select or mysql.select)(f"""
        SELECT TRIM(d.content_id) content_id,LOWER(TRIM(d.language)) language
          FROM `{mysql.schema}`.ads_drama_info d
          JOIN (SELECT d0.content_id,MAX(d0.id) id FROM `{mysql.schema}`.ads_drama_info d0
                 WHERE d0.app_id=%s AND d0.release_status=1
                   AND d0.deploy_time>%s AND d0.deploy_time<=%s{type_sql}
                 GROUP BY d0.content_id) pick ON pick.id=d.id
         WHERE TRIM(COALESCE(d.content_id,''))<>''
           AND NOT EXISTS (SELECT 1 FROM `{mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                            WHERE b.is_delete=0 AND b.type=1 AND b.content_id=d.content_id)
           AND NOT EXISTS (SELECT 1 FROM `{mysql.schema}`.ads_drama_info other FORCE INDEX(ac)
                            JOIN `{mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                              ON b.is_delete=0 AND b.type=0 AND b.content_id=other.series_code
                           WHERE other.content_id=d.content_id AND other.app_id=d.app_id)
    """, (str(config['app_id']), after, end, *types))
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
