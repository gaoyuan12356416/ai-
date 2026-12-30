"""Read-only adapter run under the deployed X Tag rules, without a publishing runtime."""
import json
import os
import re
import sys


def metadata(tags, taxonomy):
    # Prefer explicit audience labels. Never assign gender from genre.
    aliases = {'modern_romance': 'romance', 'love_after_marriage': 'love_after_vows',
               'contract_lovers': 'contract_couple', 'tragic_love': 'bitter_love',
               'wealthy_family': 'heiress', 'sweet_romance': 'sweet_love',
               'revenge': 'revenge', 'romantic_comedy': 'rom_com', 'ceo_romance': 'ceo'}
    codes = [re.sub(r'[^a-z0-9]+', '_', tag.strip().lower()).strip('_')
             for tag in tags if isinstance(tag,str)]
    topics = sorted({taxonomy.TAG_THEME[aliases.get(v,v)] for v in codes
                     if aliases.get(v,v) in taxonomy.TAG_THEME})
    audiences = set(codes) & {'female','male'}
    audience = next(iter(audiences)) if len(audiences)==1 else taxonomy.UNKNOWN
    return dict(audience=audience, themes=topics,
                labels=[taxonomy.AUDIENCES[audience]]+[taxonomy.THEMES[k] for k in topics])
