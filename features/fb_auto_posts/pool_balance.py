"""Balance original videos across eligible Pages in a single FB run."""
from collections import Counter, defaultdict, deque
from functools import lru_cache
from heapq import merge

from features.hit_drama_target import content_ids
from features.publish_candidate_pool import allowed_content
from . import drama_limit, page_caption
from .languages import page_language
from .material_quota import EXHAUSTED
from .mobo_allocation import PagePick
from .profile_material import choose_profile_material, metadata_for
from .profile_selection import Decision
from .strategy import cooldown_content_ids

POLICY = 'fb-material-coverage-v1'


def least_used(rows, counts):
    """Narrow an already eligible release slot, preserving native tie order."""
    if not rows:
        return rows
    minimum = min(counts[m.material_id] for m in rows)
    return [m for m in rows if counts[m.material_id] == minimum]


def evidence(mid, quota, kind, size):
    return dict(policy=POLICY, material_id=mid, pool_kind=kind, eligible=size,
                assigned_before=quota.counts[mid], page_limit=quota.limit)


def portrait_buckets(items, snapshot):
    """Share catalog offsets so a late preferred title survives the fresh cut."""
    groups = defaultdict(list)
    for i, (mid, item) in enumerate(items.items()):
        meta = metadata_for(item, snapshot.profile_classifications)
        groups[meta.get('audience'), tuple(meta.get('themes') or ())].append((i, mid))
    return list(groups.values())


def portrait_order(items, snapshot, groups, decision):
    by_rank = defaultdict(list)
    for group in groups:
        first = items[group[0][1]]
        by_rank[decision.rank(metadata_for(first, snapshot.profile_classifications))].append(group)
    for rank in sorted(by_rank):
        for _, mid in merge(*by_rank[rank]):
            yield mid, items[mid]


def match(choices, prior, limit, prefer, *, order=None):
    """Assign each Page at most once. All edges are already authorized.

    A path Page -> material -> owner Page -> ... adds just one assignment
    at its endpoint. Pick the cheapest reachable slot (first copy, second
    copy, ...), even when this requires moving tentative owners. This is
    incremental minimum-cost matching with convex material loads. Only
    this pass's owners can move. Previous waves are fixed starting loads.
    """
    demand = Counter(mid for mids in choices.values() for mid in mids)
    load = {mid: prior.get(mid, 0) for mid in demand}
    assigned = {}
    # Drama pools can contain thousands of edits. Store only the owners,
    # not a second index of every possible material-to-material move.
    owners = defaultdict(dict)
    indices = {mid: i for i, mid in enumerate(load)}

    @lru_cache(None)
    def mask(page):
        # Only needed when moving an existing assignment. Dense Page pools
        # frequently have identical alternatives, or differ by a few holds.
        bits = 0
        for mid in choices[page]:
            bits |= 1 << indices[mid]
        return bits

    def assign(page, mid):
        old = assigned.get(page)
        if old is not None:
            del owners[old][page]
        owners[mid][page] = None
        assigned[page] = mid

    if order is None:
        order = sorted(choices, key=lambda p: (len(choices[p]), p))
    for page in order:
        direct = choices[page]
        if not direct:
            continue
        best = min(load[mid] for mid in direct)
        floor = min(load.values())
        if limit and floor >= limit:
            break
        # Breadth first keeps direct choices and shorter moves on ties.
        via = dict.fromkeys(direct, page) if best > floor else {}
        queue = deque(via)
        seen = mask(page) if via else 0
        endpoint = None
        while best > floor and queue:
            current = queue.popleft()
            for owner in owners[current]:
                alternatives = mask(owner)
                if not (alternatives & ~seen):
                    continue
                seen |= alternatives
                for other in choices[owner]:
                    if other in via:
                        continue
                    via[other] = owner
                    queue.append(other)
                    if load[other] < best:
                        endpoint, best = other, load[other]
                        if best == floor:
                            break
                if best == floor:
                    break
        if limit and best >= limit:
            continue
        if endpoint is None:
            tied = [m for m in direct if load[m] == best]
            if best == 0:
                # Give an unseen original with few eligible Pages first refusal.
                rare = min(demand[m] for m in tied)
                tied = [m for m in tied if demand[m] == rare]
            endpoint = prefer(page, tied) if len(tied) > 1 else tied[0]
            if endpoint not in tied:
                raise ValueError('invalid FB material tie selection')
            via[endpoint] = page
        load[endpoint] += 1
        while endpoint is not None:
            owner = via[endpoint]
            previous = assigned.get(owner)
            assign(owner, endpoint)
            endpoint = previous
    return assigned


def allocate(store, conn, config, contexts, snapshots, captions, profiles, identity, now,
             *, quota, materials, slot_key, scores, candidate_limit):
    """Plan authorized Pages using the frozen template or explicit pool."""
    hit = config.get('hit_drama_publish') or {}
    pool = hit.get('candidate_pool')
    kind = pool['pool']['kind'] if pool else 'automatic'
    requested = set(pool['pool']['ids']) if kind == 'material' else None
    catalog = hit.get('catalog', 'dramawave')
    scopes, catalogs, page_items, options, picks = {}, {}, {}, {}, {}
    portraits, decisions = {}, {}
    # Preserve the ordinary ranked depth for portrait ties, even in small runs.
    by_language = Counter(ctx[0] for ctx in contexts.values())
    for pid, (lang, publish_at, _, _) in contexts.items():
        fresh_depth = max(candidate_limit, len(contexts) if pool else by_language[lang])
        pick = picks[pid] = PagePick()
        snapshot = snapshots[pid]
        if pool and lang not in scopes:
            scopes[lang] = set(allowed_content(pool, lang, catalog)).intersection(content_ids(hit, lang))
        full = set() if pool else drama_limit.full(conn, pid, config)
        # Percentile denominators and audit ranks depend on this Page's
        # full titles. Never share those results across different exclusions.
        ranked = getattr(snapshot, 'page_percentiles', None) is not None
        key = (id(snapshot), lang)
        if ranked or key not in catalogs:
            rows = drama_limit.page_candidates(snapshot, full) if ranked else snapshot.candidates
            items = {m.material_id: m for m in rows
                     if (requested is None or m.material_id in requested)
                     and (not pool or m.content_id in scopes[lang]) and page_language(m.language) == lang}
            if not ranked:
                catalogs[key] = items
        else:
            items = catalogs[key]
        decision = decisions[pid] = Decision(pid, identity, profiles)
        ordered = items.items()
        if (not pool and len(items) > fresh_depth and not decision.reason and not snapshot.profile_error
                and str(config.get('app_id')) == '1479' and snapshot.profile_classifications):
            if ranked:
                groups = portrait_buckets(items, snapshot)
            else:
                if key not in portraits:
                    portraits[key] = portrait_buckets(items, snapshot)
                groups = portraits[key]
            ordered = portrait_order(items, snapshot, groups, decision)
        blocked = cooldown_content_ids(conn, pid, publish_at, int(config.get('drama_cooldown_hours', 0)), now)
        excluded = store._cooldown_material_ids(conn, pid, int(config['cooldown_days']))
        scoped = released = allowed = False
        available = []
        fresh = 0
        for mid, m in ordered:
            if m.content_id in full:
                continue
            if not page_caption.material_eligible(config, pid, m, captions):
                continue
            scoped = True
            if m.content_id in blocked:
                continue
            released = True
            if mid in excluded:
                continue
            allowed = True
            if mid in quota.full:
                continue
            available.append(mid)
            # For N Pages, at most N-1 other assignments can consume fresh
            # choices. Never truncate before their individual exclusions.
            if requested is None and not quota.counts.get(mid):
                fresh += 1
                if fresh == fresh_depth:
                    break
        if available:
            options[pid] = tuple(available)
            # Retain just the eligible audit rows for Page-specific percentiles.
            page_items[pid] = ({mid: items[mid] for mid in available}
                               if ranked and len(available) < len(items) else items)
        elif full and snapshot.candidates and all(m.content_id in full for m in snapshot.candidates):
            pick.reason = drama_limit.EXHAUSTED
            continue
        pick.reason = ('fb_auto_no_eligible_video' if not scoped else
                       'fb_auto_no_video_after_drama_cooldown' if not released else
                       'fb_auto_no_video_after_material_cooldown' if not allowed else EXHAUSTED)

    def prefer(pid, mids):
        # Keep the native portrait/metrics/feedback decision within equal slots.
        # Recompute the audit if matching subsequently moves this Page.
        pick = picks[pid]
        pick.material, pick.selection = choose_profile_material(
            [page_items[pid][mid] for mid in mids], (), decision=decisions[pid],
            snapshot=snapshots[pid], candidate_limit=len(mids), materials=materials,
            config=config, page_id=pid, slot_key=slot_key, scores=scores)
        return pick.material.material_id

    assigned = match(options, quota.counts, quota.limit, prefer)
    usage = Counter(assigned.values())
    pool_size = len(requested) if requested is not None else len({mid for group in options.values() for mid in group})
    for pid, mid in assigned.items():
        pick = picks[pid]
        if pick.material is None or pick.material.material_id != mid:
            prefer(pid, [mid])
        pick.reason = ''
        pick.selection['material_allocation'] = dict(evidence(mid, quota, kind, len(options[pid])),
            pool_size=pool_size, assigned_this_pass=usage[mid], distinct_this_pass=len(usage))
    return picks
