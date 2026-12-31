"""Keep a first selection turn available for today's unbound prelaunch slots.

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
    last = conn.execute("""SELECT from_status FROM
        (SELECT id,from_status,event_type FROM x_auto_event ORDER BY id DESC LIMIT 256)
        WHERE event_type='task_claimed_selection' ORDER BY id DESC LIMIT 1""").fetchone()
    if last and last[0] == "pending":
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
    # Use observed supply as well as the initial catalog. Each language retains
    # a floor even if its catalog arrived late. The score only affects sequence.
    def rank(row):
        language, tried, bound, earliest = row
        supply = max(1, counts[language] + bound)
        return ((1 + tried) / supply if counts else 0, earliest, language or '')
    choices = [r for r in stats if r[3] is not None]
    return (tuple(runs), min(choices, key=rank)[0]) if choices else ()


def order(turn):
    if not turn:
        return '', ()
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
