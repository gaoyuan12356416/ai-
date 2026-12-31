"""Prefer one active reservation per account and release before repeats.

Compare only automatic siblings of the same daily template. Neither the
coverage calculation nor the queue tiebreaker creates or changes a task.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json


def _utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec='seconds')


def workload(conn, template, day, now, language=None):
    """Return bound counts by exact release, and the accounts due for a turn.

    An account with several free slots only needs one try per retry interval.
    Its peer can then use spare inventory even if that attempt had no match.
    """
    when = _utc(now)
    rows = conn.execute("""
        SELECT t.id, t.account_id, t.language, t.status, t.next_attempt_at_utc,
               t.error_code, t.material_id, t.claim_phase, t.lease_expires_at_utc,
               CASE WHEN t.material_id<>'' AND json_valid(t.selection_json)
                    THEN json_extract(t.selection_json,'$.hit_publish_timing.release_at_utc') END
        FROM x_auto_run r JOIN x_auto_task t ON t.run_id=r.id
        WHERE r.template_id=? AND r.shanghai_date=? AND r.trigger_type='auto'
          AND t.language<>'' AND (? IS NULL OR t.language=?)
          AND t.status NOT IN ('failed','canceled','skipped','no_candidate')
          AND (t.material_id<>'' OR (r.status IN ('queued','running')
              AND t.execution_queue_id IS NULL AND t.unknown_outcome=0 AND t.publish_id=''))
        """, (template, day, language, language))
    bound, due, tried = defaultdict(Counter), defaultdict(set), set()
    waiting = {}
    for tid, aid, lang, state, retry, error, mid, phase, lease, release in rows:
        if mid:
            if release and release > when:
                bound[lang, release][aid] += 1
            continue
        if state == 'retry_wait' and phase == 'selection' and error == 'x_dw_prelaunch_wait' and retry > when:
            tried.add((lang, aid))
        if state == 'selecting' and lease > when:
            due[lang].add(aid)
        if state == 'pending' or (state == 'retry_wait' and phase == 'selection'
                and error in ('x_dw_prelaunch_wait','x_dw_coverage_changed')
                and retry <= when and lease <= when):
            due[lang].add(aid)
            waiting[tid] = (lang, aid)
    for lang, aid in tried:
        due[lang].discard(aid)
    return bound, due, waiting


def order(conn, template, day, now):
    """Only move *additional* unbound slots behind uncovered peers.

    Keep receipts, recovery work, other templates and the existing language
    rotation in their original order. A known later release is a separate
    opportunity. The selector uses the live catalog for the final comparison.
    """
    bound, due, waiting = workload(conn, template, day, now)
    delay = set()
    for (lang, release), counts in bound.items():
        if due[lang] - counts.keys():
            delay.update((lang, aid) for aid in counts)
    ids = [tid for tid, key in waiting.items() if key in delay]
    if not ids:
        return '', ()
    return 'CASE WHEN id IN (SELECT value FROM json_each(?)) THEN 1 ELSE 0 END, ', (json.dumps(ids),)


def preference(conn, request, day):
    bound, due, _ = workload(conn, request.template_id, day, request.now, request.language)
    def priority(at):
        release = datetime.fromtimestamp(at, timezone.utc).isoformat()
        counts = bound[request.language, release]
        n = counts[request.account_id]
        return n, bool(n and (due[request.language] - counts.keys()))
    return priority


def first_taken(conn, task, release):
    """Called inside the original reservation transaction, before the grant."""
    return bool(conn.execute("""
        SELECT 1 FROM x_auto_run cur JOIN x_auto_run r ON
               r.template_id=cur.template_id AND r.shanghai_date=cur.shanghai_date
          JOIN x_auto_task t ON t.run_id=r.id
        WHERE cur.id=? AND r.trigger_type='auto' AND t.account_id=? AND t.material_id<>''
          AND t.status NOT IN ('failed','canceled','skipped','no_candidate')
          AND json_extract(t.selection_json,'$.hit_publish_timing.release_at_utc')=?
        LIMIT 1""", (task['run_id'], task['account_id'], release)).fetchone())
