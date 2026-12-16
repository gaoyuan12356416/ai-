"""Match Mobo originals to Pages by portrait, paid rank and remaining capacity."""
from collections import defaultdict, deque
from dataclasses import dataclass, field

from features.moboreels_upcoming import language_key
from . import page_caption, drama_limit
from .hit_profile import match_reason
from .material_quota import EXHAUSTED, EXHAUSTED_TEXT, MaterialQuota
from .mobo_paid_metrics import POLICY
from .profile_selection import Decision
from .strategy import cooldown_content_ids


@dataclass
class PagePick:
    material: object = None
    selection: dict = field(default_factory=dict)
    reason: str = ''
    counts: dict = field(default_factory=dict)


def _extend_matching(choices, starts, owners, capacity):
    """Add Pages in preference order, moving an owner only to fill an extra Page.

    The shortest alternating path tries free materials before disturbing any
    current owner. Previously matched Pages retain one of their allowed edges.
    """
    occupied_pages = {pid for assigned in owners.values() for pid in assigned}
    material_ids = {mid for options in choices.values() for mid in options}
    total_slots = sum(capacity[mid] for mid in material_ids)
    for start in starts:
        if len(occupied_pages) >= total_slots:
            break
        if start in occupied_pages:
            continue
        queue = deque([start])
        parent = {start: None}
        seen = set()
        while queue:
            page = queue.popleft()
            for mid in choices[page]:
                if mid in seen:
                    continue
                seen.add(mid)
                assigned = owners.setdefault(mid, [])
                if len(assigned) < capacity[mid]:
                    while True:
                        owners[mid].append(page)
                        if parent[page] is None:
                            break
                        previous, mid = parent[page]
                        owners[mid].remove(page)
                        page = previous
                    occupied_pages.add(start)
                    queue.clear()
                    break
                for owner in assigned:
                    if owner not in parent:
                        parent[owner] = (page, mid)
                        queue.append(owner)


def allocate(store, conn, config, publish_times, snapshots, captions, profiles, identity, now, quota=None):
    """Use current Page guards at the caller's snapshot. No writes or network I/O.

    publish_times contains only authorized, in-slot Pages. Each language pass
    matches positive audience + theme edges first. Remaining Pages may use the
    native portrait fallback. Equal portrait ranks retain catalog paid order.
    """
    picks, decisions, options, positive, sort_keys = {}, {}, {}, {}, {}
    by_language = defaultdict(list)
    quota = quota or MaterialQuota(config)
    used = quota.counts.copy()
    page_limit = len(publish_times)
    constrained = set()
    for pid, publish_at in publish_times.items():
        snap = snapshots[pid]
        pick = picks[pid] = PagePick()
        excluded = store._cooldown_material_ids(conn, pid, int(config['cooldown_days']))
        blocked = cooldown_content_ids(conn, pid, publish_at, int(config.get('drama_cooldown_hours', 0)), now)
        full_titles = set() if config.get('hit_drama_publish') else drama_limit.full(conn, pid, config)
        pool = drama_limit.page_candidates(snap, full_titles)
        if full_titles and any(m.content_id in full_titles for m in snap.candidates):
            constrained.add(pid)
        if not pool and snap.candidates and all(m.content_id in full_titles for m in snap.candidates):
            pick.reason = drama_limit.EXHAUSTED
            continue
        scoped = [m for m in pool if page_caption.material_eligible(config, pid, m, captions)]
        released = [m for m in scoped if m.content_id not in blocked]
        allowed = [m for m in released if m.material_id not in excluded]
        pick.counts = dict(catalog=len(snap.candidates), before_drama_cooldown=len(scoped),
                           after_drama_cooldown=len(released), after_material_cooldown=len(allowed))
        available = [m for m in allowed if m.material_id not in quota.full]
        if not available:
            pick.reason = ('fb_auto_no_eligible_video' if not scoped else
                           'fb_auto_no_video_after_drama_cooldown' if not released else
                           'fb_auto_no_video_after_material_cooldown' if not allowed else EXHAUSTED)
            continue

        decision = decisions[pid] = Decision(pid, identity, profiles)
        lang = language_key(available[0].language)
        by_language[lang].append(pid)
        # Rank a story once per Page. Stable ties use drama spend, then
        # material spend within that drama, as ordered in the source snapshot.
        ranks = {}
        for m in available:
            if m.content_id not in ranks:
                metadata = snap.profile_classifications.get((m.content_id, lang), {})
                missing = match_reason(decision, metadata)
                tier = 0 if not missing else 1 if metadata.get('audience') in decision.weights else 2
                ranks[m.content_id] = (tier, decision.rank(metadata) if tier < 2 else (0, 0))
        available.sort(key=lambda m: (used[m.material_id], ranks[m.content_id]))
        # Other Pages in this run can consume at most page_limit - 1 IDs.
        available = available[:page_limit]
        options[pid] = {m.material_id: m for m in available}
        positive[pid] = [m.material_id for m in available if ranks[m.content_id][0] == 0]
        sort_keys[pid] = ranks[available[0].content_id]

    for lang, pages in by_language.items():
        # Prior language groups and earlier continuations share the same slots.
        capacity = {mid: max(0, quota.limit - used[mid]) if quota.limit else len(pages)
                    for p in pages for mid in options[p]}
        full = {p: [mid for mid in positive[p] if capacity[mid]] for p in pages}
        order = sorted(pages, key=lambda p: (sort_keys[p], len(full[p]), p))
        from .pool_balance import match, evidence
        if quota.limit == 1:
            # Unique by definition. Preserve the two-phase portrait match.
            owners = {}
            _extend_matching(full, (p for p in order if full[p]), owners, capacity)
            matched_pages = {pid for assigned in owners.values() for pid in assigned}
            remaining = {p: full[p] if p in matched_pages else [mid for mid in options[p] if capacity[mid]]
                         for p in pages}
            order = sorted(pages, key=lambda p: (sort_keys[p], len(remaining[p]), p))
            _extend_matching(remaining, order, owners, capacity)
            unassigned = constrained.intersection(pages) - {p for group in owners.values() for p in group}
            if unassigned:
                _extend_matching({p: options[p] for p in pages},
                                 (p for p in order if p in unassigned), owners, capacity)
            assignments = {pid: mid for mid, assigned in owners.items() for pid in assigned}
        else:
            # A better portrait remains the tie-breaker within one usage tier.
            assignments = match({p: options[p] for p in pages}, used, quota.limit,
                                lambda p, tied: tied[0], order=order)
        for pid in pages:
            picks[pid].reason = EXHAUSTED
        used.update(assignments.values())
        for pid, mid in assignments.items():
            decision, snap = decisions[pid], snapshots[pid]
            item = options[pid][mid]
            meta = snap.profile_classifications.get((item.content_id, lang), {})
            reason = match_reason(decision, meta)
            portrait = decision.audit(meta, fallback=reason)
            portrait.update(profile_matched=not bool(reason), selected_content_id=item.content_id,
                            selected_material_id=mid)
            picks[pid].material, picks[pid].reason = item, ''
            picks[pid].selection = dict(
                arm='control', reason='paid_metric_order', tag_profile=portrait,
                material_allocation=evidence(mid, quota, 'automatic', len(options[pid])),
                mobo_allocation=dict(policy=POLICY if quota.limit == 1 else 'fb-mobo-profile-paid-page-limit-v1',
                                     max_pages_per_material=quota.limit, material_id=mid, content_id=item.content_id,
                                     metric_dates=list(snap.metric_dates), products=list(config['material_products']),
                                     metric_source='ads_custom_source_insight',
                                     drama_spend=str(item.drama_spend) if item.drama_spend is not None else None,
                                     material_spend=str(item.material_spend) if item.material_spend is not None else None))
    return picks
