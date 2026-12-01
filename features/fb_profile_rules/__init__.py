"""FB-only, versioned extensions to the authoritative classification contract."""
import json
from pathlib import Path
import unicodedata

VERSION = 'fb-profile-20261201-v1'
AUDIENCES = {'female': '女性', 'male': '男性', 'lgbtq': 'LGBTQ+', 'general': '通用',
             'young_adult': '年轻成年人群', 'family_all': '合家欢',
             'ethnic_es_pt': '特殊族裔（西语、葡语）'}
KNOWN_AUDIENCES = frozenset(AUDIENCES)


def normalized(value):
    return unicodedata.normalize('NFKC', value).strip().casefold()


def extend(aliases, themes):
    """Exact reviewed translations only; existing semantic definitions win."""
    aliases, themes = dict(aliases), dict(themes)
    data = json.loads(Path(__file__).with_name('theme_aliases.json').read_text(encoding='utf-8'))
    for theme, values in data['themes'].items():
        semantic = 'fb_theme_' + theme
        themes[semantic] = theme
        for value in values:
            aliases.setdefault(normalized(value), semantic)
    return aliases, themes


def enrich(item):
    from features.x_tag_revenue.tags import ALIASES, lookup
    from features.x_tag_revenue.taxonomy import TAG_THEME, THEMES
    aliases, themes = _maps(ALIASES, TAG_THEME)
    semantic = dict(item['semantic_tags'])
    raw = item.get('raw_labels', [])
    topics = [k for k in item['themes'] if k != '__unknown__']
    for value in raw:
        tag = aliases.get(normalized(value))
        if tag and tag in themes:
            old = lookup(value)
            if old['status'] == 'ambiguous':
                continue
            if old['id'].startswith('unmapped_'):
                semantic.pop(old['id'], None)
            semantic.setdefault(tag, THEMES[themes[tag]])
            if themes[tag] not in topics:
                topics.append(themes[tag])
    return dict(item, semantic_tags=semantic, themes=topics or ['__unknown__'],
                theme_names=[THEMES[k] for k in topics or ['__unknown__']],
                unmapped_labels=[v for k, v in semantic.items() if k.startswith(('unmapped_', 'ambiguous_'))],
                fb_rules_version=VERSION)


_cached = None


def _maps(aliases, themes):
    global _cached
    if _cached is None:
        _cached = extend(aliases, themes)
    return _cached
