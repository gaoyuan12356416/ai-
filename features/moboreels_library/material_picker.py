"""Read-only MoboBoost choices and on-demand player URLs for the drama library."""
from collections import Counter, OrderedDict
from hashlib import sha256
import json
import re
import threading
import time
from urllib.parse import urlsplit

from .material_provider import MoboBoost, ProviderError, Unavailable
from .material_ratio import asset_ratio, ratio_counts
from .promotions import PromotionError


def asset_key(story, lang, asset):
    # A renamed or replaced clip gets a new key, even at the same list position.
    fields = [str(story), str(lang), *(str(asset.get(k) or '') for k in ('id', 'asset_id', 'guid', 'name'))]
    return sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()[:24]


def _cdn(url):
    try:
        parts = urlsplit(url or '')
        if (parts.scheme == 'https' and parts.netloc == 'asset-video.cdreader.com'
                and parts.path and not re.search(r'[\x00-\x1f\\]', url)):
            return url
    except (ValueError, TypeError, AttributeError):
        pass
    return ''


def parse_keys(raw, *, single=False):
    values = str(raw or '').split(',')
    if ((single and len(values) != 1) or not all(re.fullmatch('[a-f0-9]{24}', k) for k in values)):
        raise PromotionError('请勾选需要下载的素材', 'selection_required', 400)
    return list(dict.fromkeys(values))


class MaterialPicker:
    """One shared account session. Cache metadata briefly, never media files or credentials on disk."""
    def __init__(self, provider=None):
        self.provider = provider or MoboBoost()
        # A slow player URL must not hold up submitting an already cached selection.
        self._list_lock = threading.Lock()
        self._link_lock = threading.Lock()
        self._lists = OrderedDict()
        self._links = OrderedDict()

    def choices(self, drama, refresh=False):
        story, lang = str(drama['story_id']), int(drama['lang_id'])
        scope = (story, lang)
        with self._list_lock:
            saved = self._lists.get(scope)
            if not refresh and saved and saved['until'] > time.monotonic():
                return saved
            run = dict(id=f'picker-{story}-{lang}', story_id=story, lang_id=lang)
            thumbnails = {}
            rows = self.provider.list_assets(run, thumbnails=thumbnails)
            ids = Counter(a['id'] for a in rows)
            candidates, cards = {}, []
            for pos, a in enumerate(rows, 1):
                key = asset_key(story, lang, a)
                if a.get('invalid') or ids[a['id']] != 1:
                    continue
                candidates[key] = a
                cards.append(dict(key=key, number=pos, name=a['name'], ratio=asset_ratio(a['name']),
                                  thumbnail=_cdn(thumbnails.get(a['id']))))
            if rows and not cards:
                raise Unavailable('素材清单中没有可唯一识别的素材，请刷新后重试')
            result = dict(run=run, candidates=candidates, cards=cards, omitted=len(rows)-len(cards),
                          counts=ratio_counts(cards), until=time.monotonic()+60)
            self._lists[scope] = result
            self._lists.move_to_end(scope)
            if len(self._lists) > 64:
                self._lists.popitem(last=False)
            return result

    @staticmethod
    def select(snapshot, keys):
        candidates = snapshot['candidates']
        if not keys or any(k not in candidates for k in keys):
            raise PromotionError('素材已变更，请刷新清单后重新勾选', 'selection_changed', 409)
        return [candidates[k] for k in keys]

    def preview(self, snapshot, key, refresh=False):
        asset, = self.select(snapshot, [key])
        with self._link_lock:
            cached = self._links.get(key)
            if not refresh and cached and cached[0] > time.monotonic():
                return cached[1]
            link = _cdn(self.provider.resolve(dict(run=snapshot['run'], asset=asset)))
            if not link:
                raise ProviderError('当前素材暂无可播放的预览')
            self._links[key] = (time.monotonic()+90, link)
            self._links.move_to_end(key)
            if len(self._links) > 80:
                self._links.popitem(last=False)
            return link
