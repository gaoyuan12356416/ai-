"""Per-account day. Join one spend row to an aggregate by exact day, ad and campaign."""
import collections
import gzip
import hashlib
import logging
import re
import sqlite3
import time

from catalog import CACHE, ROOT, Registry, archive, compact, unpack
from source import find_ads

LOG = logging.getLogger('dw-fb')
FACTS = ROOT / 'facts'


def spend_rows(file):
    with gzip.open(file, 'rb') as f:
        for line in f:
            ad, acct, amount = line.split()
            if not acct.startswith(b'act_') or not acct[4:].isdigit():
                continue
            yield int(ad), int(acct[4:]), int(amount)


def revenue_rows(file):
    # The same ad can have separate attribution rows by platform/data source.
    totals = {}
    with gzip.open(file, 'rb') as f:
        for line in f:
            ad, cp, iaa, iap, users, orders = line.split()
            key = (int(ad), int(cp))
            row = totals.setdefault(key, [0,0,0,0])
            row[0] += int(iaa)
            row[1] += int(iap)
            row[2] += int(users)
            row[3] += int(orders)
    return totals


def eligible(db, day, reg, rescue):
    db.execute("DROP TABLE IF EXISTS temp.paid")
    db.execute("CREATE TEMP TABLE paid(ad INTEGER PRIMARY KEY,acct INTEGER,sp INTEGER)")
    with db:
        db.executemany("INSERT INTO paid VALUES(?,?,?)", spend_rows(CACHE / (day+'.s.gz')))
    now = int(time.time())
    missing = dict(db.execute("""SELECT p.ad,p.acct FROM paid p
        LEFT JOIN ads g ON g.ad=p.ad AND g.acct=p.acct
        LEFT JOIN missing m ON m.ad=p.ad AND m.acct=p.acct
        WHERE g.ad IS NULL AND (m.at IS NULL OR m.at<?)""",(now-7200,)))
    if missing:
        LOG.info('%s looking up %d new ads', day, len(missing))
        for data in find_ads(sorted(missing)):
            with db:
                for ad,acct in reg.insert(data):
                    if missing.get(ad) == acct:
                        missing.pop(ad)
        if missing:
            fallback = rescue(missing)
            with db:
                reg.extra(fallback)
                db.executemany("INSERT OR REPLACE INTO missing VALUES (?,?,?)",
                               ((k, a, now) for k,a in missing.items() if str(k) not in fallback))
    with gzip.open(CACHE / (day+'.a.gz'),'rb') as f:
        excluded = set(map(int,f))
    rows = db.execute("""SELECT p.ad,p.acct,g.cp,g.mid,g.cr,p.sp
         FROM paid p CROSS JOIN ads g ON g.ad=p.ad AND g.acct=p.acct
         WHERE g.mid>0""")
    for ad,acct,cp,mid,cr,sp in rows:
        if cp not in excluded:
            yield ad,acct,cp,mid,cr,sp


def aggregate(rows, revenue):
    groups = {}
    for ad,acct,cp,mid,cr,sp in rows:
        rec = groups.setdefault(mid,[0,0,0,0,0,0,0,[],[]])
        rec[0] += sp
        rec[5] += 1
        credit = revenue.get((ad,cp))
        if credit is not None:
            for j, n in enumerate(credit,1):
                rec[j] += n
            rec[6] += 1
        # Prefer the highest-spend available ad when asking for a new preview.
        best = rec[7]
        if len(best)<3 or sp > best[-1][0]:
            best.append([sp,str(ad),str(acct),str(cr)])
            best.sort(reverse=True)
            del best[3:]
        rec[8].append(str(ad))
    return groups


def build_days(db, days, rescue, *, force=False):
    FACTS.mkdir(exist_ok=True)
    reg = Registry(db)
    results = {}
    for day in reversed(days):
        token = hashlib.sha256()
        for kind in 'sra':
            token.update((CACHE / (day+'.'+kind+'.gz')).read_bytes())
        stamp = token.hexdigest()
        f = FACTS / (day+'.gz')
        marker = FACTS/(day+'.sha')
        if not force and f.exists() and marker.exists() and marker.read_text().strip()==stamp:
            results[day] = f
            continue
        s = time.monotonic()
        revenue = revenue_rows(CACHE / (day+'.r.gz'))
        groups = aggregate(eligible(db, day, reg, rescue),revenue)
        del revenue
        if not groups and len(days)>1 and day != days[-1]:
            raise RuntimeError('no eligible ads for '+day)
        totals = [sum(r[i] for r in groups.values()) for i in range(7)]
        LOG.info('facts %s materials=%d totals=%s seconds=%.1f',day,len(groups),totals,time.monotonic()-s)
        archive(f,compact(groups))
        marker.write_text(stamp)
        results[day] = f
        del groups
    return results


def open_day(f):
    return {int(mid):row for mid,row in unpack(f).items()}
