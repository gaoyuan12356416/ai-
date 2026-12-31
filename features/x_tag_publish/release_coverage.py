"""Cover new DramaWave IDs before using spare slots for repeats."""
from datetime import datetime, timedelta, timezone

from features.x_auto_posts.repositories import canonical_language
from features.x_auto_posts.selector import NoEligibleMaterial, SelectionError

POLICY = 'dw_prelaunch_v1'
DAY = 86400
RECHECK = 900
FALLBACK_SECONDS = 3600
# 画像模板测试-新号专铺新剧. Its identity survives edits, unlike the display name.
NEW_ACCOUNT_TEMPLATE_ID = 9_000_000_000_003


def applies(request, run, reserve):
    return (reserve and getattr(run, 'trigger_type', None) == 'auto'
            and request.rules.drama.launch_window_days == '-1~0'
            and {p.casefold() for p in request.rules.material_products} == {'dramawave'}
            and not any(run.blacklist_snapshot.get(k) for k in
                        ('candidate_pool', 'hit_drama_publish', 'hit_material_publish')))


def inventory(source, config, day, blocked):
    """Persist a batch-level denominator, including languages with zero accounts."""
    from features import social_random_schedule as daily
    from features.material_products import selected
    if (config.get('drama_launch_window_days') != '-1~0'
            or {s.casefold() for s in selected(config)} != {'dramawave'}
            or config.get('hit_drama_publish') or config.get('hit_material_publish')
            or config.get('candidate_pool')):
        return None
    anchor = int(datetime.fromisoformat(daily.utc_at(day).replace('Z','+00:00')).timestamp())
    result = dict(policy=POLICY, anchor=anchor)
    types = {str(t) for t in config.get('drama_rule', {}).get('resource_type_v2') or ()}
    try:
        rows = source._stream_select(f"""
            SELECT DISTINCT content_id, language, resource_type_v2
            FROM `{source.schema}`.ads_drama_info FORCE INDEX(ranca)
            WHERE app_id=%s AND release_status=1 AND drama_status IN (2,3)
              AND deploy_time>%s AND deploy_time<=%s""", (1479, anchor, anchor+DAY))
        result['stories'] = {str(r['content_id']).strip(): canonical_language(r['language'])
                             for r in rows if r.get('content_id') and r.get('language')
                             and str(r['content_id']).strip() not in blocked
                             and (not types or str(r['resource_type_v2']) in types)}
    except Exception as exc:
        # A failed diagnostic must never replace live per-account selection.
        import logging
        result['inventory_unavailable'] = True
        logging.getLogger(__name__).warning('DW launch inventory: %s', type(exc).__name__)
    return result


def summary(plan, tasks):
    from collections import Counter
    stories = dict(plan.get('stories', {}))
    for task in tasks:
        scoped = (task.selection or {}).get('release_coverage') or {}
        for cid in scoped.get('catalog_ids', ()):
            stories[cid] = scoped['language']
    slots = Counter(canonical_language(t.language) for t in tasks if t.language and
                    t.status not in ('skipped','canceled'))
    assigned = {t.content_id for t in tasks if t.content_id and t.status not in
                ('failed','canceled','skipped','no_candidate')}
    remaining = sorted(stories.keys() - assigned)
    return dict(policy=POLICY, scanned_at=plan['anchor'], total=len(stories),
                inventory_unavailable=bool(plan.get('inventory_unavailable')),
                unassigned=remaining, no_language_account=[cid for cid in remaining if not slots[stories[cid]]],
                slots_by_language=dict(slots))


def launch_anchor(run):
    from features import social_random_schedule as daily
    at = daily.utc_at(run.shanghai_date) if run.schedule_policy == daily.POLICY else run.created_at
    return int(datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp())


class WaitForRelease(SelectionError):
    def __init__(self, deadline, now, content_ids, *, all_slots=False):
        self.retry_at = min(datetime.fromtimestamp(deadline, timezone.utc),
                            now + timedelta(seconds=RECHECK))
        message = ('暂无可用素材，保留本频道原名额，上线前复查同语种素材 ' if all_slots else
                   '原预发窗口内仍有未覆盖剧目，保留此名额复查同语种素材 ')
        super().__init__('x_dw_prelaunch_wait',
                         message + '、'.join(sorted(content_ids)[:10]), 503)


def ordered(store, request, ranked, rows, blocked, context):
    """Prioritize uncovered titles independently from which empty slots wait.

    A successful reservation is the only coverage signal. Never change a bound
    task. Rediscover the original interval on retries, keeping the live gates.
    """
    language = canonical_language(request.language)
    anchor = request.release_anchor
    now = int(request.now.timestamp())
    from features import social_random_schedule as daily
    run = store.get_run(request.run_id)
    lower = anchor + int(run.schedule_policy == daily.POLICY)
    wanted = {d.content_id: d.deploy_time for d in rows if
              d.catalog == 'dramawave' and d.app_id == 1479 and d.release_status == 1
              and canonical_language(d.language) == language and d.content_id not in blocked
              and lower <= d.deploy_time <= anchor + DAY
              and (not request.rules.drama.resource_types or
                   d.resource_type_v2 in request.rules.drama.resource_types)}
    all_slots = request.template_id == NEW_ACCOUNT_TEMPLATE_ID
    if all_slots:
        # A language may be absent from the catalog at midnight. Keep looking
        # inside the original window only. Each known title expires separately.
        deadline = max(wanted.values(), default=anchor + DAY)
        if now >= deadline:
            raise NoEligibleMaterial({'x_dw_prelaunch_closed': 1})
        wanted = {cid: at for cid, at in wanted.items() if at > now}
    with store._reader() as conn:
        if all_slots:
            from features.x_auto_posts.prelaunch_accounts import preference, shared_slots
            priority = preference(conn, request, run.shanghai_date)
            done, prior, free = shared_slots(conn, request.run_id, language, wanted)
        else:
            peers = conn.execute("""
                SELECT id,language,status,content_id FROM x_auto_task WHERE run_id=?
                ORDER BY id""", (request.run_id,)).fetchall()
            prior = {r[0] for r in conn.execute("""
                SELECT DISTINCT t.content_id FROM x_auto_run cur
                JOIN x_auto_run r ON r.template_id=cur.template_id AND r.shanghai_date=cur.shanghai_date
                JOIN x_auto_task t ON t.run_id=r.id
                WHERE cur.id=? AND r.id<>cur.id AND r.trigger_type='auto'
                  AND t.content_id<>'' AND t.status NOT IN ('failed','canceled','skipped','no_candidate')
                """, (request.run_id,))}
            done = {cid for _,_,status,cid in peers if cid and status not in
                    ('failed','canceled','skipped','no_candidate')}
            free = [tid for tid,lang,status,cid in peers if not cid and lang and
                    status in ('pending','selecting','retry_wait') and canonical_language(lang) == language]
    missing = wanted.keys() - done
    active = {cid for cid in missing if now < wanted[cid] + DAY}
    # When there are fewer accounts than dramas, the second run should
    # keep its last slots for IDs that have not had a single chance today.
    new_today = active - prior
    protect_new = bool(new_today) and request.task_id in free[-len(new_today):]
    context['coverage'] = dict(policy=POLICY, anchor=anchor, language=language,
                               catalog_ids=sorted(wanted), missing=sorted(missing),
                               new_today=sorted(new_today), slots_left=len(free))
    if all_slots:
        context['coverage'].update(before_release=True, shared_slots=len(free),
                                   held_slots=min(len(new_today), len(free)), release_times=wanted)
        if request.task_id not in free:
            raise WaitForRelease(deadline, request.now, wanted, all_slots=True)
    # Preserve portrait order within a priority, including deterministic ties.
    choices = [row for row in ranked if row.content_id in wanted and
               now <= wanted[row.content_id]+DAY]
    choices.sort(key=lambda row: (row.content_id in done, row.content_id in prior))
    if all_slots:
        # Only an imminent protected release can yield its otherwise idle
        # slot, and only to a title with the same language and release time.
        # Each unseen title consumes one shared slot, regardless of how many
        # runs are still missing it. A blank task can serve any new title.
        imminent = {wanted[cid] for cid in new_today if wanted[cid] - now <= FALLBACK_SECONDS}
        primary, spare = [], []
        for row in choices:
            cid = row.content_id
            at = wanted[cid]
            count, defer = priority(at)
            if defer:
                continue
            if protect_new and cid not in new_today:
                if at in imminent and len(free) > sum(wanted[k] != at for k in new_today):
                    spare.append((count, row))
            else:
                primary.append((count, row))
        for fallback, group in ((False, primary), (True, spare)):
            for count, row in sorted(group, key=lambda pair: pair[0]):
                context['coverage'].update(first_at_release=count == 0,
                    already_at_release=count, final_hour_fallback=fallback)
                yield row
    else:
        reserved = bool(active) and request.task_id in free[-len(active):]
        for row in choices:
            if reserved and row.content_id in done:
                break
            if protect_new and row.content_id in prior:
                continue
            yield row
    if all_slots:
        # Reached only when NO candidate could be reserved, even if every
        # title already has a different account. Never create a second task.
        raise WaitForRelease(deadline, request.now, wanted, all_slots=True)
    if reserved:
        pending = new_today if protect_new else active
        raise WaitForRelease(max(wanted[cid]+DAY for cid in pending), request.now, pending)
