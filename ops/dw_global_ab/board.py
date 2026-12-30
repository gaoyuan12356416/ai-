"""Publish an admin-only aggregate for the global 5% / 5% experiment."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path

import report as r
from split import REG, STATE

HERE = Path(__file__).resolve().parent
WEB = r.BASE / 'board'
FIELDS = 'visits new i a p refund fi fa fp paid firstPaid'.split()


def enrollments(cut, state=STATE, registry=REG):
    """Keep the first platform and drama fixed, even for cross-link visitors."""
    with closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True, timeout=4)) as db:
        rows = db.execute("""
            SELECT visitor,arm,at,site,device,
              (SELECT public FROM links l WHERE l.visitor=v.visitor ORDER BY at,rowid LIMIT 1)
            FROM visits v WHERE v.at<?""", ((cut + 1) * r.DAY,)).fetchall()
    keys = sorted({row[5] for row in rows if row[5]})
    dramas = {}
    try:
        with closing(sqlite3.connect(registry.as_uri() + '?mode=ro', uri=True, timeout=4)) as db:
            for i in range(0, len(keys), 500):
                batch = keys[i:i+500]
                sql = 'SELECT public,site,dp FROM links WHERE public IN (' + ','.join('?' * len(batch)) + ')'
                for public, site, dp in db.execute(sql, batch):
                    if re.fullmatch('[a-zA-Z0-9_-]{1,48}', dp):
                        dramas[public,site] = dp
    except sqlite3.Error:
        print('drama mapping partially unavailable', flush=True)
    return {v: (arm, at // r.DAY, site, device, dramas.get((public,site), ''))
            for v, arm, at, site, device, public in rows}


def titles(ids):
    # Exact content variant only. A duplicate, ambiguous label must not split the money.
    opts = defaultdict(set)
    keys = sorted(k for k in ids if re.fullmatch('[a-zA-Z0-9_-]{1,48}', k))
    if not keys:
        return {}
    sql = ['SET SESSION MAX_EXECUTION_TIME=6000; START TRANSACTION READ ONLY; SELECT @@read_only;']
    for offset in range(0, len(keys), 200):
        literals = ','.join("'" + k + "'" for k in keys[offset:offset+200])
        sql.append("""SELECT DISTINCT HEX(JSON_ARRAY(content_id,TRIM(name),language))
          FROM ads_drama_info WHERE app_id=1479 AND content_id IN (""" + literals + ') LIMIT 2000;')
    try:
        for key, name, lang in r.decode(r.query('\n'.join(sql) + '\nCOMMIT;', timeout=20)):
            if key in ids and name:
                opts[key].add((str(name)[:180], str(lang or '')[:12]))
    except Exception as exc:
        print('title lookup unavailable', type(exc).__name__, flush=True)
    return {key: next(iter(values)) for key, values in opts.items() if len(values) == 1}


def aggregate(snap, facts, profiles):
    start = snap['start'] // r.DAY
    daily = defaultdict(Counter)
    # A cell contains a cohort, a revenue date and first-touch dimensions.
    def cell(v, d=None):
        arm, cohort, site, device, dp = profiles[v]
        if d is None:
            d = cohort
        return daily[d-start, arm, cohort-start, site, device, dp]

    for v in profiles:
        cell(v)['visits'] += 1
    paid, first_paid = set(), set()
    for v, d, first, new, i, a, p, refund, payer in facts:
        row = cell(v, d)
        row.update(new=new, i=i, a=a, p=p, refund=refund)
        if d == first:
            row.update(fi=i, fa=a, fp=p)
        if payer:
            if (payer, d) not in paid:
                row['paid'] += 1
                paid.add((payer, d))
            if payer not in first_paid:
                row['firstPaid'] += 1
                first_paid.add(payer)
    results = []
    totals = defaultdict(Counter)
    for key, row in sorted(daily.items()):
        idx, arm, cohort, *_ = key
        if not 0 <= idx - cohort <= 6:
            raise ValueError('cohort window')
        totals[r.iso(idx+start), arm].update(row)
        values = [row[k] for k in FIELDS]
        if any(values):
            while values[-1] == 0:
                values.pop()
            results.append([*key, *values])
    for day, sides in snap['days'].items():
        for arm, expected in sides.items():
            row = totals[day,arm]
            for k in ('visits', 'new', 'i', 'a', 'p', 'refund'):
                if row[k] != expected.get(k, 0):
                    raise ValueError('aggregate mismatch ' + day + arm + k)
            if row['fi'] + row['fa'] != expected.get('fresh', 0):
                raise ValueError('new income mismatch')
    if len(first_paid) != snap['paying_users']:
        raise ValueError('payer mismatch')
    return results


def archive(snap, root):
    result = {}
    for day in sorted(snap['days']):
        try:
            obj = json.loads((root / (day + '.json')).read_text(encoding='utf-8'))
            if obj['asof'] == day and obj['start'] == snap['start'] and not obj['missing']:
                result[day] = {arm: [[obj['days'][day][arm].get(k, 0) for k in ('i','a')],
                                     [obj[arm].get(k, 0) for k in ('i','a')]] for arm in 'AB'}
        except (OSError, KeyError, ValueError, TypeError):
            continue
    return result


def render(data):
    template = (HERE / 'board.html').read_text(encoding='utf-8')
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    return (template.replace('/*STYLE*/', (HERE / 'board.css').read_text(encoding='utf-8'))
            .replace('/*LOGIC*/', (HERE / 'board.js').read_text(encoding='utf-8'))
            .replace('/*SNAPSHOT*/', payload))


def publish(snap, facts, now, dest=WEB):
    if snap['missing']:
        print('incomplete sources, keeping last complete dashboard', snap['missing'], flush=True)
        return False
    cut = snap['start'] // r.DAY + len(snap['days']) - 1
    profiles = enrollments(cut)
    cells = aggregate(snap, facts, profiles)
    labels = titles({p[-1] for p in profiles.values()})
    data = dict(asof=snap['asof'], refreshed=now, start=snap['start'], end=snap['end'],
                stopped=int(r.STOP.stat().st_mtime) if r.STOP.exists() else None,
                days=sorted(snap['days']), fields=FIELDS, rows=cells, titles=labels,
                archive=archive(snap, r.OUT), hits=[[s[k]['hits'] for k in 'AB']
                                                   for _,s in sorted(snap['days'].items())],
                exclusions=snap['excluded'], filtered=snap['filtered'], status=r.status(snap))
    html = render(data)
    with tempfile.NamedTemporaryFile(dir=dest, mode='w', encoding='utf-8', delete=False) as f:
        f.write(html)
    path = Path(f.name)
    try:
        path.chmod(0o640)
        if dest == WEB:
            import grp
            os.chown(path, -1, grp.getgrnam('nginx').gr_gid)
        os.replace(path, dest / 'index.html')
    finally:
        path.unlink(missing_ok=True)
    print('updated', snap['asof'], 'rows', len(cells), 'titles', len(labels),
          'A', snap['A']['income'], 'B', snap['B']['income'], flush=True)
    return True


def refresh(now, dest=WEB):
    w = json.loads(r.SLOT.read_text())
    last = (w['end']-1) // r.DAY
    if r.STOP.is_file():
        last = min(last, int(r.STOP.stat().st_mtime) // r.DAY)
    cut = now // r.DAY - 1
    if not w['start'] // r.DAY <= cut <= last + 6:
        return
    facts = []
    snap = r.compute(w, cut, facts)
    if not publish(snap, facts, now, dest):
        raise RuntimeError('refresh incomplete')


if __name__ == '__main__':
    if sys.argv[1:] == ['refresh']:
        refresh(int(time.time()))
    else:
        raise SystemExit('use refresh via service')
