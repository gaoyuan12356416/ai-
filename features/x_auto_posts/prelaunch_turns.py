"""Share selection turns between prelaunch, due manual work and rechecks.

Run in the claim transaction. This only orders already-admissible work. No
release, entitlement, reservation, account or receipt checks are replaced.
"""
from collections import Counter
import json
from features import social_random_schedule as daily

NEW = 9_000_000_000_003


def preferred(conn, current_dt):
    # Alternate with the unmodified ordering. Receipt/prepare turns do not reset
    # the cursor. All runners and process restarts share committed audit events.
    last = conn.execute("""SELECT e.from_status,t.trigger_priority FROM
        (SELECT id,task_id,from_status,event_type FROM x_auto_event ORDER BY id DESC LIMIT 256) e
        JOIN x_auto_task t ON t.id=e.task_id
        WHERE e.event_type='task_claimed_selection' ORDER BY e.id DESC LIMIT 1""").fetchone()
    # Manual first selections use the ordinary turn, not a prelaunch turn.
    if last and last[0] == "pending" and last[1] == 1:
        return ()
    day = daily.local_day(current_dt)
    rows = conn.execute("""SELECT r.id,r.blacklist_snapshot_json
        FROM x_auto_run r WHERE r.template_id=? AND r.trigger_type='auto'
        AND r.shanghai_date=? AND r.schedule_policy=? AND r.status IN ('queued','running')
        AND EXISTS(SELECT 1 FROM x_auto_task t WHERE t.run_id=r.id AND t.status='pending'
        AND t.selected_at_utc='' AND t.material_id='' AND t.execution_queue_id IS NULL)
        ORDER BY r.id""", (NEW, day, daily.POLICY)).fetchall()
    runs, stories = [], {}
    for rid, snapshot in rows:
        try:
            inv = json.loads(snapshot).get('release_inventory') or {}
            if inv.get('policy') != 'dw_prelaunch_v1':
                continue
            runs.append(int(rid))
            # Daily runs overlap. Count distinct dramas, never four copies of one.
            for cid, lang in (inv.get('stories') or {}).items():
                if isinstance(lang, str):
                    stories[cid] = lang
        except (ValueError, AttributeError, TypeError):
            continue  # Diagnostic data cannot block the ordinary queue.
    if not runs:
        return ()
    q = ','.join('?' for _ in runs)
    stats = conn.execute("""SELECT language, SUM(selected_at_utc<>''), SUM(material_id<>''),
        MIN(CASE WHEN status='pending' AND selected_at_utc='' AND material_id=''
            AND execution_queue_id IS NULL THEN scheduled_at_utc END)
        FROM x_auto_task WHERE run_id IN (""" + q + ") GROUP BY language", runs).fetchall()
    counts = Counter(stories.values())
    choices = [r for r in stats if r[3] is not None]
    if not choices:
        return ()
    # Measure recent turns, not all slots earlier in the day. Otherwise a late
    # increase in supply could give one language a whole backlog of turns.
    history = conn.execute("""SELECT t.language FROM (
        SELECT id,task_id,details_json,event_type,from_status FROM x_auto_event
        ORDER BY id DESC LIMIT 512) e JOIN x_auto_task t ON t.id=e.task_id
        WHERE e.event_type='task_claimed_selection' AND e.from_status='pending'
        AND t.run_id IN (""" + q + """) AND e.details_json LIKE '%"prelaunch_first_turn"%'
        ORDER BY e.id DESC LIMIT 20""", runs)
    return tuple(runs), next_language(choices, counts, (r[0] for r in history))


def next_language(choices, counts, recent):
    # A high match rate can at most double a catalog's weight. Retain a
    # floor for languages with newly arrived or missing snapshot metadata.
    weights = {lang: max(1, counts.get(lang, 0)) * (1 + min(1, bound / max(1, tried)))
               for lang, tried, bound, _ in choices}
    seen = Counter(lang for lang in recent if lang in weights)
    scale = (1 + sum(seen.values())) / sum(weights.values())
    def rank(row):
        lang, _, _, earliest = row
        return seen[lang] - scale * weights[lang], earliest, lang or ''
    return min(choices, key=rank)[0]


def ordinary_order(conn, current):
    # Automatic rechecks precede all pending work in the original status
    # ordering. With a continuous retry backlog, share those turns with due
    # manual requests. Only committed selection claims advance this cursor.
    if not conn.execute("""SELECT 1 FROM x_auto_task WHERE status='pending'
            AND trigger_priority=0 AND scheduled_at_utc<=? LIMIT 1""", (current,)).fetchone():
        return '', ()
    last = conn.execute("""SELECT t.trigger_priority FROM (
            SELECT id,task_id,from_status,event_type FROM x_auto_event ORDER BY id DESC LIMIT 256
        ) e JOIN x_auto_task t ON t.id=e.task_id
        WHERE e.event_type='task_claimed_selection' AND (
            (e.from_status='pending' AND t.trigger_priority=0) OR
            (e.from_status='retry_wait' AND t.trigger_priority=1))
        ORDER BY e.id DESC LIMIT 1""").fetchone()
    if last and last[0] == 0:
        return '', ()
    return ("""CASE
        WHEN status NOT IN ('pending','retry_wait') OR
             (status='retry_wait' AND (claim_phase<>'selection' OR trigger_priority=0
              OR material_id<>'' OR execution_queue_id IS NOT NULL OR unknown_outcome=1)) THEN 0
        WHEN status='pending' AND trigger_priority=0 AND scheduled_at_utc<=?
             AND selected_at_utc='' AND material_id='' AND execution_queue_id IS NULL
             AND unknown_outcome=0 THEN 1
        ELSE 2 END, """, (current,))


def order(turn, conn, current):
    if not turn:
        return ordinary_order(conn, current)
    runs, language = turn
    marks = ','.join('?' for _ in runs)
    # Existing receipt alternation stays first, followed by bound and recovery
    # work. Only a selection retry can yield to a fresh, admitted pending slot.
    return ("""CASE
        WHEN status NOT IN ('pending','retry_wait') OR
             (status='retry_wait' AND claim_phase<>'selection') THEN 0
        WHEN status='pending' AND selected_at_utc='' AND material_id=''
             AND execution_queue_id IS NULL AND run_id IN (""" + marks + """)
             THEN CASE WHEN language=? THEN 1 ELSE 2 END
        ELSE 3 END, """, (*runs, language))
