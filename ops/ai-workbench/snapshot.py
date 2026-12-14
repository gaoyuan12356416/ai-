"""Read bounded business facts from existing owners. Never call a publisher."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
import time

DATA = Path('/mnt/data-disk')
DB = {
    'tt': DATA/'tt-promotion/promotion.sqlite3',
    'fb': DATA/'fb-auto-post-publisher/fb-auto-post.sqlite3',
    'x': DATA/'x-tag-publisher/auto/x-auto-post.sqlite3',
    'sync': DATA/'youtube-cover-material-sync/sync.sqlite3',
    'main': Path('/root/drama_material_service/data/drama_material_jobs.sqlite3'),
}
BJ = timezone(timedelta(hours=8))
MISSING = 'fb_page_missing_eligible_token'
QUOTA = 'fb_auto_batch_materials_exhausted'
POLICY = "coalesce(nullif(planned_publish_at_utc,''),created_at_utc)"


def windows(now):
    midnight = now.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    def utc(offset):
        return (midnight + timedelta(days=offset)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    return utc(-7), utc(0), utc(1)


def read(name, build, *args):
    with closing(sqlite3.connect(DB[name].as_uri()+'?mode=ro', uri=True, timeout=1)) as conn:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('PRAGMA cache_size=-6000')
        conn.execute('PRAGMA temp_store=MEMORY')
        deadline = time.monotonic()+15
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        conn.execute('BEGIN')
        return build(conn, *args)


def tt(conn, dates):
    def period(left, right):
        status = dict(conn.execute('SELECT status, count(*) FROM tt_auto_task '
                                   'WHERE scheduled_at_utc>=? AND scheduled_at_utc<? GROUP BY status', (left, right)))
        receipt, links = conn.execute("""SELECT count(DISTINCT publish_id),
             count(DISTINCT CASE WHEN coalesce(publish_url,'')='' THEN publish_id END)
             FROM tt_auto_task WHERE status='published' AND publish_id<>''
             AND scheduled_at_utc>=? AND scheduled_at_utc<?""", (left, right)).fetchone()
        actual = conn.execute("""SELECT count(DISTINCT publish_id) FROM tt_auto_task
                 WHERE status='published' AND publish_id<>'' AND published_at_utc>=? AND published_at_utc<?""",
                              (left, right)).fetchone()[0]
        return dict(planned=sum(status.values()), confirmed=receipt, missingLinks=links, actual=actual,
                    noCandidate=status.get('no_candidate', 0), failed=status.get('failed', 0),
                    review=status.get('reconciling', 0)+status.get('unknown', 0))
    return dict(week=period(*dates[:2]), today=period(*dates[1:]))


def fb(conn, dates):
    week, today, tomorrow = dates
    missing = Counter()
    seen = Counter()
    review = Counter()
    quotas = Counter()
    daily = Counter()
    # Uses fb_log_auto_day. Count a Page once across templates. No names, users or tokens.
    unknown = checking = today_review = 0
    for page, template, state, reason, stamp, flagged in conn.execute(
            f"SELECT page_id,template_id,status,skip_reason,{POLICY},unknown_outcome FROM fb_auto_task "
            f"WHERE {POLICY}>=? AND {POLICY}<?", (week,tomorrow)):
        if stamp >= today:
            daily[state] += 1
            today_review += int(state == 'unknown' or flagged == 1)
            continue
        if state == 'unknown' or flagged == 1:
            review[str(template)] += 1
            if state == 'unknown':
                unknown += 1
            else:
                checking += 1
        seen[str(page)] += 1
        if reason == MISSING:
            missing[str(page)] += 1
        if reason == QUOTA:
            quotas[str(template)] += 1
    samples = defaultdict(list)
    # Per-batch figures must cover the entire run, even if its schedule crosses midnight.
    for run, tid, version, date, queued, config in conn.execute("""
          SELECT id,template_id,template_version,planned_publish_at_utc,queued_tasks,config_json
          FROM fb_auto_run WHERE status IN ('completed','partial_failed') AND completed_at_utc>=?
          AND total_pages>0 ORDER BY id DESC LIMIT 160""", (week,)):
        key = f'{tid}.{version}'
        if len(samples[key]) >= 5:
            continue
        planned, confirmed, materials, exhausted, denied = conn.execute("""
            SELECT count(*),count(DISTINCT CASE WHEN status='published' AND graph_post_id<>'' THEN graph_post_id END),
            count(DISTINCT CASE WHEN material_id<>'' AND coalesce(skip_reason,'')<>'fb_auto_page_task_conflict'
              THEN material_id END),sum(skip_reason=?),sum(skip_reason=?)
            FROM fb_auto_task WHERE run_id=?""", (QUOTA, MISSING, run)).fetchone()
        if planned:
            samples[key].append(dict(run=run, planned=planned, queued=queued, confirmed=confirmed,
                                     materials=materials, exhausted=exhausted or 0, denied=denied or 0,
                                     limit=json.loads(config).get('max_pages_per_material')))
    pages = [[k, n] for k, n in missing.most_common() if k.isdigit() and seen[k] == n]
    return dict(week=dict(total=sum(seen.values()), pages=len(missing), onlyMissing=len(pages),
                         review=unknown+checking, unknown=unknown, checking=checking,
                         reviewByTemplate=review, exhausted=sum(quotas.values()),
                         quotaByTemplate=quotas), today=dict(total=sum(daily.values()), review=today_review),
                samples=samples), pages


def x(conn, dates):
    return dict(zip(('review','timing','scheduled'), conn.execute("""
        SELECT count(CASE WHEN status='unknown' OR unknown_outcome=1 OR
               error_code='x_auto_execution_ended_unknown' THEN 1 END),
               count(CASE WHEN status='failed' AND error_code='x_auto_hit_timing_invalid' THEN 1 END),
               count(CASE WHEN status='ready' THEN 1 END)
        FROM x_auto_task WHERE scheduled_at_utc>=? AND scheduled_at_utc<?""", dates[1:]).fetchone()))


def main_stats(conn, dates):
    videos = dict(conn.execute("""SELECT video_state,count(*) FROM drama_youtube_publish
                     WHERE created_at_utc>=? AND created_at_utc<? GROUP BY video_state""", dates[:2]))
    midnight = dates[1].replace('T',' ')
    stats = conn.execute("""SELECT count(*),avg(strftime('%s',started_at)-strftime('%s',created_at)),
        avg(strftime('%s',finished_at)-strftime('%s',started_at)) FROM drama_screenshot_job
        WHERE status='done' AND created_at>=? AND started_at>=created_at AND finished_at>=started_at
        AND started_at<>''""", (midnight,)).fetchone()
    queued = conn.execute("SELECT count(*) FROM drama_screenshot_job WHERE status='queued'").fetchone()[0]
    return dict(youtube=videos, queued=queued, done=stats[0], wait=stats[1], processing=stats[2])


def cover_totals(conn):
    # Only classify an owner hold before the first attempt. Never hide pending receipts.
    states = dict(conn.execute("SELECT state,count(*) FROM cover_sync GROUP BY state"))
    states['ownerHeld'] = conn.execute("""SELECT count(*) FROM cover_sync
        WHERE state='custom_pending' AND attempts=0 AND error='person_mapping_not_unique'""").fetchone()[0]
    # Export only the identifiers required to look up a hold, never the raw source or request.
    holds = []
    for raw, held in conn.execute("""SELECT source,
            state='custom_pending' AND attempts=0 AND error='person_mapping_not_unique'
            FROM cover_sync WHERE state IN ('custom_pending','unknown','accepted')
            ORDER BY 2,updated_at,key LIMIT 200"""):
        try:
            item = json.loads(raw)
            if not isinstance(item, dict):
                continue
        except (ValueError, TypeError):
            continue
        task, video = str(item.get('task_id', '')), str(item.get('video_id', ''))
        holds.append(dict(task=task if re.fullmatch(r'[A-Za-z0-9_-]{1,96}', task) else '',
                          video=video if re.fullmatch(r'[A-Za-z0-9_-]{11}', video) else '',
                          owner=bool(held)))
    states['holds'] = holds
    try:
        status = json.loads((DATA/'youtube-cover-material-sync/status.json').read_text())
        if isinstance(status, dict):
            states['stalled'] = max(0, int(status.get('stalled_rounds', 0)))
    except (OSError, TypeError, ValueError, OverflowError):
        pass
    return states


def daily(now):
    status = json.loads((DATA/'ai-image-daily-v3/status.json').read_text())
    if status['state'] != 'published':
        raise ValueError('unverified')
    date = datetime.strptime(status['report_date'], '%Y-%m-%d').date()
    expected = (now-timedelta(days=1 if now.hour >= 9 else 2)).date()
    result = dict(date=str(date), expected=str(expected), lag=max(0, (expected-date).days), checked=now.isoformat())
    # Older manifests do not guarantee a timestamp with a timezone.
    try:
        published = datetime.fromisoformat(str(status.get('published_at') or '').replace('Z', '+00:00'))
        if published.tzinfo is not None:
            result['publishedBj'] = published.astimezone(BJ).strftime('%m-%d %H:%M')
    except ValueError:
        pass
    return result


def write(path, value):
    draft = path.with_suffix('.tmp')
    draft.write_bytes(json.dumps(value, separators=(',',':')).encode())
    os.chmod(draft, 0o640)
    os.replace(draft, path)


def collect(out, now):
    dates = windows(now)
    data = dict(checked=now.isoformat(timespec='seconds'), weekStart=str(now.date()-timedelta(days=7)),
                weekEnd=str(now.date()-timedelta(days=1)))
    sources = {
        'tt': lambda: read('tt', tt, dates), 'x': lambda: read('x', x, dates),
        'fb': lambda: read('fb', fb, dates), 'main': lambda: read('main', main_stats, dates),
        'sync': lambda: read('sync', cover_totals),
        'daily': lambda: daily(now),
    }
    for name, build in sources.items():
        started = time.monotonic()
        try:
            value = build()
            if name == 'fb':
                value, pages = value
                write(out/'pages.json', dict(checked=data['checked'], pages=pages))
            data[name] = value
            print(name, round(time.monotonic()-started, 2))
        except (sqlite3.Error, OSError, KeyError, ValueError, TypeError) as error:
            print(name, type(error).__name__, file=sys.stderr)
            data[name] = None
    write(out/'daily.json', data['daily'] or {'unavailable':True})
    write(out/'summary.json', data)
    return data


if __name__ == '__main__':
    collect(Path(sys.argv[1]), datetime.now(BJ))
