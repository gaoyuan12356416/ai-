"""Per-Page lifetime capacity for template selections, across runs and versions."""
from dataclasses import replace

from features.fb_video_publish.moboreels import contains
from features.social_material_effects.percentile import select

LIMIT = 2
EXHAUSTED = 'fb_auto_page_drama_limit'


def full(conn, page_id, config):
    """Use the Page/content index. One task counts once, even with many attempts."""
    mobo = contains(config.get('message_template'))
    return {cid for cid, in conn.execute("""
        SELECT content_id FROM fb_auto_task
        WHERE page_id=? AND content_id<>''
          AND (status IN ('planned','preparing','queued','ready','running','submitted','unknown','published')
               OR unknown_outcome=1)
          AND (moboreels_json NOT IN ('','{}'))=?
        GROUP BY content_id HAVING count(*)>=?
    """, (str(page_id), int(mobo), LIMIT))}


def depths(conn, pages, config):
    """Size shared reads only. The binding decision always rereads under BEGIN IMMEDIATE."""
    from .languages import page_language
    result = {}
    for page in pages:
        lang = page_language(page.language)
        if lang and page.eligible_token_count > 0:
            result[lang] = max(result.get(lang, 0), len(full(conn, page.page_id, config)))
    return result


def shared_limit(config, language, limit, per_drama):
    # A full title can take at most per_drama positions from a ranked bucket.
    # The Page's own limit is applied only after removing those titles.
    depth = config.get('_drama_depths', {}).get(language, 0)
    # One further title can fill while the shared catalog is being read.
    if language in config.get('_drama_depths', {}):
        depth += 1
    return limit + depth * (per_drama or limit)


class PagePercentiles:
    """Sort shared metric keys once. Each Page has its own two denominators.

    Keep metadata-only dramas in stage one. Stage two uses only materials from
    that Page's surviving dramas. Ties use the native percentile ordering.
    """
    def __init__(self, social, drama_ids, material_keys):
        self.rules = social.percent_rules
        self.ordered = {}
        for level, keys in (('drama', drama_ids), ('material', material_keys)):
            rule = self.rules[level]
            if rule is not None:
                _, audit = select(keys, dict(rule, percent=100),
                                  lambda key, metric: social.percentile_value(level, key, metric),
                                  language=social.language,
                                  identity=(lambda key: key[1]) if level == 'material' else None)
                self.ordered[level] = audit

    def _winners(self, level, allowed):
        rule = self.rules[level]
        if rule is None:
            return None
        order = self.ordered[level]
        keys = [key for key in order if allowed(key)]
        keep = (len(keys) * rule['percent'] + 99) // 100
        return {key: dict(order[key], percent=rule['percent'], rank=i, population=len(keys), retained=keep)
                for i, key in enumerate(keys[:keep], 1)}

    def filter(self, rows, blocked):
        dramas = self._winners('drama', lambda cid: cid not in blocked)

        def allowed(cid):
            return cid not in blocked and (dramas is None or cid in dramas)

        materials = self._winners('material', lambda key: allowed(key[0]))
        for item in rows:
            cid, key = item.content_id, (item.content_id, item.material_id)
            if not allowed(cid) or (materials is not None and key not in materials):
                continue
            audit = dict(item.social_effect)
            if dramas is not None:
                audit['drama'] = dict(audit['drama'], top_percent=dramas[cid])
            if materials is not None:
                audit['material'] = dict(audit['material'], top_percent=materials[key])
            yield replace(item, social_effect=audit)


def page_candidates(snapshot, blocked):
    ranks = getattr(snapshot, 'page_percentiles', None)
    if ranks is not None:
        return list(ranks.filter(snapshot.candidates, blocked))
    if not blocked:
        return snapshot.candidates
    return [item for item in snapshot.candidates if item.content_id not in blocked]
