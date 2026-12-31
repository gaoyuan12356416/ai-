"""Minute schedules in Beijing time. A day and ordinal identify a run across edits."""
from datetime import timedelta
import random
import re
import time

from ai_video_editing.runtime import packed, check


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


def normalize(p, raw):
    mode=raw.get("schedule_mode","fixed")
    check(mode in ("fixed","random"), "recut_time","请选择执行方式")
    clock=raw.get("time","11:30")
    slots=raw.get("times",[clock]) if mode=="fixed" else [clock]
    check(isinstance(slots,list) and slots and all(isinstance(t,str) and
          re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",t) for t in slots),
          "recut_time","请设置北京时间，格式为 HH:MM")
    slots=sorted(set(slots))
    count=raw.get("runs_per_day",1)
    check(type(count) is int and 1<=count<=1440,"recut_time","每天执行次数请填写 1–1440 的整数")
    days=raw.get("weekdays",list(range(1,8)))
    check(isinstance(days,list) and days and all(type(x) is int and 1<=x<=7 for x in days),
          "recut_time","请至少选择一个执行日")
    p.update(time=slots[0],schedule_mode=mode,runs_per_day=len(slots) if mode=="fixed" else count)
    if len(slots)>1:
        p['times']=slots
    if len(set(days))<7:
        p['weekdays']=sorted(set(days))


def save_offset(db, cfg):
    if cfg.get('recut', {}).get('schedule_mode') == 'random' and cfg['enabled']:
        # A new version can change the frequency. Budget only the as-yet
        # unstarted slots, without moving completed work to new identities.
        # Replacements share a scheduled time; only real executions count toward the frequency.
        counter = ("count(distinct json_extract(info,'$.scheduled_at'))"
                   if cfg['recut'].get('source')=='romance_catalog' else 'coalesce(max(slot),0)')
        cfg['recut_offset'] = db.execute(
            f'SELECT {counter} FROM recut_run WHERE template=? AND day=? AND slot>0',
            (cfg['id'], cfg['updated_at'][:10])).fetchone()[0]


def times(cfg, day):
    p = cfg['recut']
    date = day.isoformat()
    if not cfg['enabled'] or cfg['updated_at'][:10] > date:
        return []
    if not p.get('scheduled', True) or day.isoweekday() not in p.get('weekdays',range(1,8)):
        return []
    if p.get('schedule_mode') != 'random':
        return [(i,t) for i,t in enumerate(p.get('times',[p['time']]),1)
                if cfg['updated_at'][:16] <= date+' '+t]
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
    if cfg.get('recut',{}).get('source')=='romance_catalog':
        from .romance_daily import slot
        return slot(db,cfg,day)
    used = {row[0] for row in db.execute('SELECT slot FROM recut_run WHERE template=? AND day=?',
                                        (cfg['id'], day.isoformat()))}
    return [(i, t) for i, t in times(cfg, day) if i not in used]


def overview(db, cfg, day):
    left = pending(db, cfg, day)
    following = left
    date = day
    for offset in range(1,8):
        if following:
            break
        date = day + timedelta(days=offset)
        following = times(cfg,date)
    next_at = date.isoformat()+' '+following[0][1] if following else ''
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
