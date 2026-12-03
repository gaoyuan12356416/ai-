"""Allocate each original Mobo material to at most one Page in an ordinary FB run."""
from collections import defaultdict, deque
from dataclasses import dataclass, field

from features.moboreels_upcoming import language_key
from . import page_caption
from .hit_profile import match_reason
from .mobo_paid_metrics import POLICY
from .profile_selection import Decision
from .strategy import cooldown_content_ids


EXHAUSTED = 'fb_auto_batch_materials_exhausted'
EXHAUSTED_TEXT = '本批符合该 Page 条件的素材已分配给其他 Page'


@dataclass
class PagePick:
    material: object = None
    selection: dict = field(default_factory=dict)
    reason: str = ''
    counts: dict = field(default_factory=dict)


def _extend_matching(choices, starts, owners):
    """Add Pages in preference order, moving an owner only to fill an extra Page.

    The shortest alternating path tries free materials before disturbing any
    current owner. Previously matched Pages retain one of their allowed edges.
    """
    occupied_pages = set(owners.values())
    material_ids = {mid for options in choices.values() for mid in options}
    for start in starts:
        if len(owners) == len(material_ids):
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
                owner = owners.get(mid)
                if owner is None:
                    while True:
                        owners[mid] = page
                        if parent[page] is None:
                            break
                        page, mid = parent[page]
                    occupied_pages.add(start)
                    queue.clear()
                    break
                if owner not in parent:
                    parent[owner] = (page, mid)
                    queue.append(owner)


def assigned_in_run(conn, run_id):
    """A continued run also owns material already frozen on its earlier tasks."""
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT material_id FROM fb_auto_task WHERE run_id=? AND material_id<>''", (run_id,))}


def allocate(store, conn, config, publish_times, snapshots, captions, profiles, identity, now, used=()):
    """Use current Page guards at the caller's snapshot. No writes or network I/O.

    publish_times contains only authorized, in-slot Pages. Each language pass
    matches positive audience + theme edges first. Remaining Pages may use the
    native portrait fallback. Equal portrait ranks retain catalog paid order.
    """
    picks, decisions, options, positive, sort_keys = {}, {}, {}, {}, {}
    by_language = defaultdict(list)
    used = set(used)
    page_limit = len(publish_times)
    for pid, publish_at in publish_times.items():
        snap = snapshots[pid]
        pick = picks[pid] = PagePick()
        excluded = store._cooldown_material_ids(conn, pid, int(config['cooldown_days']))
        blocked = cooldown_content_ids(conn, pid, publish_at, int(config.get('drama_cooldown_hours', 0)), now)
        scoped = [m for m in snap.candidates if page_caption.material_eligible(config, pid, m, captions)]
        released = [m for m in scoped if m.content_id not in blocked]
        allowed = [m for m in released if m.material_id not in excluded]
        pick.counts = dict(catalog=len(snap.candidates), before_drama_cooldown=len(scoped),
                           after_drama_cooldown=len(released), after_material_cooldown=len(allowed))
        available = [m for m in allowed if m.material_id not in used]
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
        available.sort(key=lambda m: ranks[m.content_id])
        # Other Pages in this run can consume at most page_limit - 1 IDs.
        available = available[:page_limit]
        options[pid] = [m.material_id for m in available]
        positive[pid] = [m.material_id for m in available if ranks[m.content_id][0] == 0]
        sort_keys[pid] = ranks[available[0].content_id]

    for lang, pages in by_language.items():
        # Language guards normally make these sets disjoint. The shared used
        # set also handles two source-language aliases resolving to the same ID.
        full = {p: [mid for mid in positive[p] if mid not in used] for p in pages}
        order = sorted(pages, key=lambda p: (sort_keys[p], len(full[p]), p))
        owners = {}
        _extend_matching(full, (p for p in order if full[p]), owners)
        matched_pages = set(owners.values())
        remaining = {p: full[p] if p in matched_pages else [mid for mid in options[p] if mid not in used]
                     for p in pages}
        order = sorted(pages, key=lambda p: (sort_keys[p], len(remaining[p]), p))
        _extend_matching(remaining, order, owners)
        used.update(owners)
        for pid in pages:
            picks[pid].reason = EXHAUSTED
        for mid, pid in owners.items():
            decision, snap = decisions[pid], snapshots[pid]
            item = next(m for m in snap.candidates if m.material_id == mid)
            meta = snap.profile_classifications.get((item.content_id, lang), {})
            reason = match_reason(decision, meta)
            portrait = decision.audit(meta, fallback=reason)
            portrait.update(profile_matched=not bool(reason), selected_content_id=item.content_id,
                            selected_material_id=mid)
            picks[pid].material, picks[pid].reason = item, ''
            picks[pid].selection = dict(
                arm='control', reason='paid_metric_order', tag_profile=portrait,
                mobo_allocation=dict(policy=POLICY, material_id=mid, content_id=item.content_id,
                                     metric_dates=list(snap.metric_dates), products=list(config['material_products']),
                                     metric_source='ads_custom_source_insight',
                                     drama_spend=str(item.drama_spend) if item.drama_spend is not None else None,
                                     material_spend=str(item.material_spend) if item.material_spend is not None else None))
    return picks
