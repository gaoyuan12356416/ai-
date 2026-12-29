"""Only explicitly commissioned clip orders may use the social material catalog."""
import hashlib
import json
import re
from pathlib import Path

PRODUCT = 'Drama-社媒专用素材'
ROOT = Path('/mnt/data-disk/clip-batches/deliveries')


def no_profile(decision):
    """Only an empty audience/theme profile allows language-only selection."""
    if decision.reason:
        return decision.reason in ('no_revenue_history','no_positive_revenue','no_valid_audience_profile')
    return not any(decision.node_weights.get((audience,)) for audience in decision.weights)


def fingerprint(lane, tid, uid, version, pairs):
    raw = json.dumps([lane, int(tid), str(uid), int(version), pairs], separators=(',',':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def authorization(lane, key, tid, uid, version, ids, root=ROOT):
    if not key.startswith('dwcut_'):
        return None
    if not re.fullmatch('dwcut_[a-f0-9]{48}',key):
        raise ValueError('二剪操作编号无效')
    try:
        order = json.loads((root/key).read_bytes())
        pairs = order['pairs']
        if (not pairs or [v[0] for v in pairs] != ids or
                order['scope'] != fingerprint(lane,tid,uid,version,pairs)):
            raise ValueError
    except (OSError,ValueError,TypeError,KeyError,IndexError):
        raise ValueError('二剪入库回执与发布目标不一致') from None
    return pairs


class RestrictedSource:
    """Per-call view for TT. The reader and strict resolver still enforce all native checks."""
    def __init__(self, source, pairs):
        from copy import copy
        self.inner=copy(source)
        self.inner.product=PRODUCT
        self.mapping=dict(pairs)

    def __getattr__(self, key):
        return getattr(self.inner,key)

    def list_drama_rows(self, **kw):
        ids=set(self.mapping.values())
        return [r for r in self.inner.list_drama_rows(**kw) if str(r.content_id) in ids]

    def list_material_rows(self, **kw):
        return [r for r in self.inner.list_material_rows(**kw)
                if r.product==PRODUCT and self.mapping.get(str(r.material_id))==str(r.content_id)]
