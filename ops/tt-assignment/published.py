"""Read current ad identities from TikTok. A suggestion is never publication evidence."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json

import requests

from bindings import handle, name, proof


READ_ERRORS = (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError)
FIELDS = json.dumps(["advertiser_id", "campaign_id", "ad_id", "identity_type", "identity_id",
                     "identity_authorized_bc_id"])


def _identities(rows, by_user):
    # A name alone is ambiguous. Resolve the advertiser's UUID through the verified
    # BC, username and display-name binding, including conflicts outside our pool.
    by_id = defaultdict(set)
    for row in rows:
        uid = str(row.get("identity_id") or "")
        if not uid or row.get("identity_type") != "BC_AUTH_TT":
            continue
        bc = str(row.get("identity_authorized_bc_id") or "")
        user, label = handle(row.get("username")), name(row.get("display_name"))
        ch = by_user.get((bc, user))
        aid = None
        if ch and user and label and ch["proof"] == proof(bc, ch["asset_id"], user, label):
            aid = ch["asset_id"]
        by_id[uid].add((bc, aid))
    return {uid: next(iter(items)) for uid, items in by_id.items() if len(items) == 1}


def _account(api, acc, keys, by_user):
    stats = Counter()
    try:
        identities = _identities(
            api.pages("identity/get/", "identity_list", advertiser_id=acc,
                      identity_type="BC_AUTH_TT", page_size=100), by_user
        )
    except READ_ERRORS:
        return {}, Counter(identity_read_failed=len(keys))
    observed = defaultdict(set)
    ids = sorted({k[0] for k in keys})
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            # Historical spend remains real after an ad leaves the default status filter.
            filters = {"ad_ids": chunk, "primary_status": "STATUS_ALL"}
            rows = api.pages("ad/get/", "list", advertiser_id=acc, page_size=100,
                             filtering=json.dumps(filters, separators=(",", ":")), fields=FIELDS)
        except READ_ERRORS:
            stats["ad_read_failed"] += len(chunk)
            continue
        stats["pages_read"] += 1
        for row in rows:
            key = tuple(str(row.get(k) or "") for k in ("ad_id", "advertiser_id", "campaign_id"))
            if key not in keys or key[0] not in chunk:
                continue
            bc, aid = identities.get(str(row.get("identity_id") or ""), (None, None))
            if row.get("identity_type") != "BC_AUTH_TT" or str(row.get("identity_authorized_bc_id") or bc) != bc:
                aid = None
            observed[key].add(aid)
    result = {}
    for key, assets in observed.items():
        if len(assets) == 1 and None not in assets:
            result[key] = next(iter(assets))
        else:
            stats["unverified_or_outside_pool"] += 1
    stats["not_returned"] += len(keys) - len(observed) - stats["ad_read_failed"]
    return result, stats


def resolve(keys, by_user, client, audit):
    grouped = defaultdict(set)
    for key in keys:
        grouped[key[1]].add(key)

    def read(acc):
        with closing(client()) as api:
            return _account(api, acc, grouped[acc], by_user)

    result = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for matches, stats in pool.map(read, grouped):
            result.update(matches)
            audit.update(stats)
    if grouped and not audit["pages_read"]:
        raise RuntimeError("paid_ad_api_unavailable")
    return result
