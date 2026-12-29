"""Minute schedules in Beijing time. A day and ordinal identify a run across edits."""
from datetime import timedelta
import random
import time

from ai_video_editing.runtime import packed


def setup(db):
    # The previous primary key covered a whole day. Preserve every historical
    # run as slot 1, with the exact same batch, selection and delivery links.
    columns = {r['name'] for r in db.execute('PRAGMA table_info(recut_run)')}
    if 'slot' in columns:
        return
    if columns:
        db.execute('ALTER TABLE recut_run RENAME TO recut_run_daily')
    db.execute("""CREATE TABLE recut_run(
        template TEXT NOT NULL,day TEXT NOT NULL,version INTEGER NOT NULL,bid TEXT UNIQUE,
        info TEXT NOT NULL,stage TEXT NOT NULL,error TEXT NOT NULL DEFAULT '',updated REAL NOT NULL,
        slot INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(template,day,slot))""")
    if columns:
        db.execute("""INSERT INTO recut_run(template,day,version,bid,info,stage,error,updated)
                      SELECT template,day,version,bid,info,stage,error,updated FROM recut_run_daily""")
        db.execute('DROP TABLE recut_run_daily')


def save_offset(db, cfg):
    if cfg.get('recut', {}).get('schedule_mode') == 'random' and cfg['enabled']:
        # A new version can change the frequency. Budget only the as-yet
        # unstarted slots, without moving completed work to new identities.
        cfg['recut_offset'] = db.execute(
            'SELECT coalesce(max(slot),0) FROM recut_run WHERE template=? AND day=?',
            (cfg['id'], cfg['updated_at'][:10])).fetchone()[0]


def times(cfg, day):
    p = cfg['recut']
    date = day.isoformat()
    if not cfg['enabled'] or cfg['updated_at'][:10] > date:
        return []
    if p.get('schedule_mode') != 'random':
        return [(1, p['time'])] if cfg['updated_at'][:16] <= date+' '+p['time'] else []
    start = used = 0
    if cfg['updated_at'][:10] == date:
        h, m = map(int, cfg['updated_at'][11:16].split(':'))
        start = h*60 + m + 1
        used = cfg.get('recut_offset', 0)
    # Draw once per equal interval, including on a partial first day. The
    # same template/day reproduces the draw after a restart or page refresh.
    remaining = 1440-start
    n = min(remaining, p['runs_per_day']-used)
    rng = random.Random(f"dw-recut/{cfg['id']}/{date}/{start}/{n}")
    result = []
    for i in range(n):
        minute = start + rng.randrange(i*remaining//n, (i+1)*remaining//n)
        result.append((used+i+1, f'{minute//60:02d}:{minute%60:02d}'))
    return result


def pending(db, cfg, day):
    used = {row[0] for row in db.execute('SELECT slot FROM recut_run WHERE template=? AND day=?',
                                        (cfg['id'], day.isoformat()))}
    return [(i, t) for i, t in times(cfg, day) if i not in used]


def overview(db, cfg, day):
    left = pending(db, cfg, day)
    tomorrow = day + timedelta(days=1)
    following = left or times(cfg, tomorrow)
    next_at = (day if left else tomorrow).isoformat()+' '+following[0][1] if following else ''
    return dict(day=day.isoformat(), remaining=[t for _,t in left], next_at=next_at)


def operation_id(tid, info):
    prefix = 'recut-parent:' if info.get('supersedes') else 'recut:'
    slot = info.get('slot', 1)
    return prefix + tid + ':' + info['day'] + (f':{slot}' if slot > 1 else '')


def no_batch(store, cfg, info, stage, error):
    with store.db(True) as db:
        db.execute("""INSERT OR IGNORE INTO recut_run(template,day,slot,version,info,stage,error,updated)
            SELECT id,?,?,?,?,?,?,? FROM templates WHERE id=? AND json_extract(config,'$.version')=?""",
            (info['day'], info.get('slot',1), cfg['version'], packed(info), stage, error,
             time.time(), cfg['id'], cfg['version']))
