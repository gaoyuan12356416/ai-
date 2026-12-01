"""Exact-count social ranking within one canonical language, before target holds."""
from collections.abc import Mapping

METRICS = ('views', 'likes', 'comments', 'shares', 'revenue')
POLICY = 'social-language-top-percent-v1'


def normalize(value):
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {'metric', 'percent'}:
        raise ValueError('社媒百分比需要排名指标和百分比')
    metric, percent = value['metric'], value['percent']
    if metric not in METRICS or type(percent) is not int or not 1 <= percent <= 100:
        raise ValueError('社媒排名指标无效或百分比不是 1–100 的整数')
    return dict(metric=metric, percent=percent)


def enabled(config):
    return any(config.get(level + '_rule', {}).get('social_top_percent') is not None
               for level in ('drama', 'material'))


def rules_enabled(rules):
    return any(getattr(getattr(rules, level), 'social_top_percent', None) is not None
               for level in ('drama', 'material'))


def canonical_identity(key):
    """Numeric material IDs sort numerically; catalog/content identities lexically."""
    parts = key if isinstance(key, tuple) else (key,)
    return tuple((0, int(str(p))) if str(p).isdigit() else (1, str(p)) for p in parts)


def select(keys, rule, value, *, language, identity=None):
    """Return a frozen membership and compact per-winner audit; None means disabled."""
    rule = normalize(rule)
    if rule is None:
        return None, {}
    known = [(key, value(key, rule['metric'])) for key in dict.fromkeys(keys)]
    known = [(key, number) for key, number in known if number is not None]
    known.sort(key=lambda row: (-row[1], canonical_identity(identity(row[0]) if identity else row[0])))
    count = (len(known) * rule['percent'] + 99) // 100
    audit = {key: dict(policy=POLICY, language=language, metric=rule['metric'],
                      percent=rule['percent'], population=len(known), retained=count,
                      rank=index, value=str(number))
             for index, (key, number) in enumerate(known[:count], 1)}
    return set(audit), audit
