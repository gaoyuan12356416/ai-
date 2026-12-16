"""Balance one explicit Facebook material pool, without changing previous tasks."""
from collections import Counter, defaultdict, deque

from features.hit_drama_target import content_ids
from features.publish_candidate_pool import allowed_content
from . import drama_limit, page_caption
from .languages import page_language
from .material_quota import EXHAUSTED
from .mobo_allocation import PagePick
from .profile_material import choose_profile_material
from .profile_selection import Decision
from .strategy import cooldown_content_ids

POLICY = 'fb-material-coverage-v1'


def match(choices, prior, limit, prefer):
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
    # Index alternate edges by material. Visiting a popular original must
    # not require rescanning all its owners' full candidate lists.
    moves = defaultdict(dict)

    def assign(page, mid):
        old = assigned.get(page)
        for other in choices[page]:
            if old is not None and other != old:
                users = moves[old][other]
                del users[page]
                if not users:
                    del moves[old][other]
            if other != mid:
                moves[mid].setdefault(other, {})[page] = None
        assigned[page] = mid

    for page in sorted(choices, key=lambda p: (len(choices[p]), p)):
        direct = choices[page]
        if not direct:
            continue
        best = min(load[mid] for mid in direct)
        floor = min(load.values())
        if limit and floor >= limit:
            break
        # Breadth first keeps direct choices and shorter moves on ties.
        via = dict.fromkeys(direct, page)
        queue = deque(direct)
        endpoint = None
        while queue and best > floor:
            current = queue.popleft()
            for other, users in moves[current].items():
                if other in via:
                    continue
                via[other] = next(iter(users))
                queue.append(other)
                if load[other] < best:
                    endpoint, best = other, load[other]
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
        load[endpoint] += 1
        while endpoint is not None:
            owner = via[endpoint]
            previous = assigned.get(owner)
            assign(owner, endpoint)
            endpoint = previous
    return assigned


def allocate(store, conn, config, contexts, snapshots, captions, profiles, identity, now,
             *, quota, materials, slot_key, scores):
    """Plan only authorized, in-slot Pages for an explicit material-ID list."""
    hit = config['hit_drama_publish']
    pool = hit['candidate_pool']
    requested = set(pool['pool']['ids'])
    catalog = hit.get('catalog', 'dramawave')
    scopes, options, picks = {}, {}, {}
    for pid, (lang, publish_at, _, _) in contexts.items():
        pick = picks[pid] = PagePick()
        if lang not in scopes:
            scopes[lang] = set(allowed_content(pool, lang, catalog)).intersection(content_ids(hit, lang))
        scoped = [m for m in drama_limit.page_candidates(snapshots[pid], set())
                  if m.material_id in requested and m.content_id in scopes[lang] and page_language(m.language) == lang
                  and page_caption.material_eligible(config, pid, m, captions)]
        if not scoped:
            pick.reason = 'fb_auto_no_eligible_video'
            continue
        blocked = cooldown_content_ids(conn, pid, publish_at, int(config.get('drama_cooldown_hours', 0)), now)
        released = [m for m in scoped if m.content_id not in blocked]
        if not released:
            pick.reason = 'fb_auto_no_video_after_drama_cooldown'
            continue
        excluded = store._cooldown_material_ids(conn, pid, int(config['cooldown_days']))
        allowed = {m.material_id: m for m in released if m.material_id not in excluded}
        if not allowed:
            pick.reason = 'fb_auto_no_video_after_material_cooldown'
            continue
        options[pid] = {mid: m for mid, m in allowed.items() if mid not in quota.full}
        pick.reason = EXHAUSTED

    def prefer(pid, mids):
        # Keep the native portrait/metrics/feedback decision within equal slots.
        # Recompute the audit if matching subsequently moves this Page.
        pick = picks[pid]
        pick.material, pick.selection = choose_profile_material(
            [options[pid][mid] for mid in mids], (), decision=Decision(pid, identity, profiles),
            snapshot=snapshots[pid], candidate_limit=len(requested), materials=materials,
            config=config, page_id=pid, slot_key=slot_key, scores=scores)
        return pick.material.material_id

    assigned = match(options, quota.counts, quota.limit, prefer)
    usage = Counter(assigned.values())
    for pid, mid in assigned.items():
        pick = picks[pid]
        if pick.material is None or pick.material.material_id != mid:
            prefer(pid, [mid])
        pick.reason = ''
        pick.selection['material_allocation'] = dict(
            policy=POLICY, material_id=mid, pool_size=len(requested), eligible=len(options[pid]),
            assigned_before=quota.counts[mid], assigned_this_pass=usage[mid],
            distinct_this_pass=len(usage), page_limit=quota.limit)
    return picks
