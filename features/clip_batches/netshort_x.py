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


def candidates(req):
    from features.x_auto_posts.publisher import account_duration_limit_seconds
    from features.x_auto_posts.x_sidecar import XPostAutoBridgeClient
    from features.x_tag_publish.policy import Decision
    from features.x_tag_publish.hit_drama import match_reason
    from features.x_tag_revenue import taxonomy
    from recut_paid import channel_language, portraits
    from dw_clip_pool import no_profile
    client=XPostAutoBridgeClient(os.environ['X_POST_AUTOMATION_INTERNAL_URL'],
                                 os.environ['X_POST_AUTO_INTERNAL_TOKEN'])
    accounts = [a for a in client.accounts() if a.get('publish_eligible')
                and str(a['id']) in req['allowed'] and a.get('x_user_id')
                and channel_language(a)==req['language']
                and account_duration_limit_seconds(a)*1000 >= req['ms']]
    snapshot = portraits(accounts)
    if snapshot is None:
        raise RuntimeError('profile unavailable')
    info = metadata(req['tags'],taxonomy)
    rows=[]
    for a in accounts:
        profile = Decision(a,['netshort', req['material_id']],snapshot)
        fallback = no_profile(profile)
        if not fallback and match_reason(profile,info):
            continue
        rows.append(dict(id=str(a['id']), external=str(a['x_user_id']), name='@'+(a.get('username') or str(a['id'])),
                         reason='同语种 · 暂无有效画像' if fallback else '同语种 · 画像匹配',
                         fallback=fallback, maximum=account_duration_limit_seconds(a)))
    return dict(items=sorted(rows,key=lambda a:(a['fallback'],a['name'])), labels=info['labels'])


if __name__ == '__main__':
    print(json.dumps(candidates(json.load(sys.stdin)),ensure_ascii=False))
