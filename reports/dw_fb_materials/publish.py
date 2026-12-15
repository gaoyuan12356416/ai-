"""Build a complete read-only report; publish with one atomic rename."""
import collections
import datetime as dt
import json
import logging
import os
import re
import sqlite3
import time

from catalog import CACHE, ROOT, compact, unpack, archive
from facts import open_day
from facebook import references, post_fallback
from source import TZ, drama_details

LOG = logging.getLogger('dw-fb')
SCHEMA = """
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
PRAGMA temp_store=MEMORY;
CREATE TABLE info(body TEXT);
CREATE TABLE material(mid INTEGER PRIMARY KEY,cid TEXT,name TEXT,series TEXT,title TEXT,lang TEXT,
                      mode INTEGER,added INTEGER,changed INTEGER,ref TEXT);
CREATE TABLE lookup(kind TEXT,value TEXT,mid INTEGER,ref TEXT,
                    PRIMARY KEY(kind,value,mid)) WITHOUT ROWID;
CREATE TABLE daily(day TEXT,mid INTEGER,sp INTEGER,iaa INTEGER,iap INTEGER,users INTEGER,
                   orders INTEGER,ads INTEGER,credit INTEGER,own INTEGER,PRIMARY KEY(day,mid)) WITHOUT ROWID;
CREATE TABLE members(mid INTEGER,day TEXT,ids TEXT,PRIMARY KEY(mid,day)) WITHOUT ROWID;
"""
SUMS = 'sum(sp),sum(iaa),sum(iap),sum(users),sum(orders),sum(ads),sum(credit)'


def valid_reference(ref):
    if not ref:
        return False
    ad,src,vid,creative,story,short,mode,path,other = ref
    if short and not re.fullmatch(r'https://fb\.me/[a-zA-Z0-9_-]+',short):
        return False
    if story and not re.fullmatch(r'\d+_\d+',story):
        return False
    if path and (not re.fullmatch(r'/[a-zA-Z0-9_.-]+/videos/\d+/',path) or not path.endswith('/'+vid+'/')):
        return False
    return bool(ad and (short or story) and mode in (0,1,2)
                and all(not f or str(f).isdigit() for f in (ad,src,vid,creative)))


def add_materials(report, mids, titles, old, previews, best):
    refs = {}
    count = collections.Counter()
    for mid, label in mids.items():
        cid, name = label.split('\t',1)
        prior = old.get(label)
        series,title,lang = titles.get(cid,prior[:3] if prior else ['','',''])
        changes = prior[5] if prior else []
        options = prior[4] if prior else [previews.get(label)]
        options = [o for o in options if valid_reference(o)]
        ref = options[0] if options else [best[mid][0][1],'','',best[mid][0][3],'','',3,'',0]
        refs[mid] = ref[0]
        state = ref[6] if ref[5] else 4 if ref[4] else 3
        count[state]+=1
        if not series:
            count['missing_series']+=1
        report.execute('INSERT INTO material VALUES(?,?,?,?,?,?,?,?,?,?)',
            (mid,cid,name,series,title,lang,state,prior[3] if prior else 0,int(bool(changes)),compact(ref).decode()))
        search = []
        for i, item in enumerate(options):
            encoded = compact(item).decode() if i else ''
            for kind, ident in (('ad',item[0]),('video',item[1]),('video',item[2]),('creative',item[3]),
                                ('post',item[4].split('_')[-1])):
                if ident:
                    search.append((kind,ident,mid,encoded))
        for item in changes:
            search.extend((kind,ident,mid,'') for kind,ident in zip(('ad','video','video','creative'),item) if ident)
        report.executemany("INSERT OR IGNORE INTO lookup VALUES(?,?,?,?)",search)
    return refs, count


def write_days(report, inputs, refs):
    totals = {}
    for day,f in sorted(inputs.items()):
        data = open_day(f)
        sums = [0]*7
        days = []
        members = []
        for mid,row in data.items():
            ids = row[8]
            if len(ids)!=row[5] or len(ids)!=len(set(ids)) or row[6]>row[5] or row[0]<=0:
                raise RuntimeError('invalid day '+day)
            days.append((day,mid,*row[:7],int(refs[mid] in ids)))
            members.append((mid,day,' '+' '.join(ids)+' '))
            for i, value in enumerate(row[:7]):
                sums[i] += value
        report.executemany('INSERT INTO daily VALUES(?,?,?,?,?,?,?,?,?,?)',days)
        report.executemany('INSERT INTO members VALUES(?,?,?)',members)
        check = list(report.execute("SELECT "+SUMS+" FROM daily WHERE day=?",(day,)).fetchone())
        if sums != [v or 0 for v in check]:
            raise RuntimeError('totals mismatch')
        totals[day] = [len(days)] + sums
        LOG.info('checked day=%s names=%s ads=%s spend_cents=%s revenue_cents=%s',
                 day,len(days),sums[5],sums[0],sums[1]+sums[2])
    return totals


def publish(db, days, inputs, reader, budget):
    seed = unpack(ROOT/'seed.gz')['seed'] if (ROOT/'seed.gz').is_file() else {}
    labels = dict(db.execute('SELECT mid,label FROM material'))
    best = {}
    for day in reversed(days):
        for mid,rec in open_day(inputs[day]).items():
            if mid not in best:
                best[mid] = rec[7]
            elif len(best[mid])<3:
                prev = best[mid]
                best[mid] = prev + [row for row in rec[7] if row[1] not in {z[1] for z in prev}][:3-len(prev)]
    mids = {mid:labels[mid] for mid in sorted(best)}
    src = {v.partition('\t')[0] for v in mids.values()}
    titles = drama_details(src)
    for label in seed:
        titles.setdefault(label.partition('\t')[0],seed[label][:3])
    previews = references()
    needed = {label:best[mid] for mid,label in mids.items() if label not in seed and label not in previews}
    LOG.info("titles=%d/%d materials=%d references pending=%d",len(titles),len(src),len(mids),len(needed))
    reader.fill(needed,previews,budget=budget)
    pending = {n:r for n,r in needed.items() if n not in previews}
    if pending:
        previews.update(post_fallback(pending))
    path = ROOT/'next.sqlite'
    path.unlink(missing_ok=True)
    report = sqlite3.connect(path)
    try:
        report.executescript(SCHEMA)
        refs, states = add_materials(report,mids,titles,seed,previews,best)
        LOG.info('preview states %s',states)
        totals = write_days(report,inputs,refs)
        report.executescript("""
          CREATE INDEX daily_mid ON daily(mid,day);
          CREATE INDEX series_lookup ON material(series);
          CREATE INDEX content_lookup ON material(cid);
          CREATE INDEX lang_lookup ON material(lang);
        """)
        end = dt.datetime.now(TZ)
        info = dict(days=days, totals=totals, languages=sorted({t[2] for t in titles.values() if t[2]}),
                    generated=end.strftime('%Y-%m-%d %H:%M:%S'), names=len(best), states=dict(states),
                    asof={d:dt.datetime.fromtimestamp(min((CACHE/(d+'.'+k+'.gz')).stat().st_mtime
                              for k in 'sra'),TZ).strftime('%Y-%m-%d %H:%M:%S') for d in days})
        report.execute('INSERT INTO info VALUES(?)',(compact(info).decode(),))
        report.commit()
        if report.execute('PRAGMA quick_check').fetchone()[0]!='ok':
            raise RuntimeError("report integrity check failed")
    finally:
        report.close()
    with path.open('rb') as file:
        os.fsync(file.fileno())
    final = ROOT/'report.sqlite'
    if final.exists():
        backup = ROOT/'previous.sqlite.tmp'
        backup.unlink(missing_ok=True)
        os.link(final,backup)
        backup.replace(ROOT/'previous.sqlite')
    path.replace(final)
    LOG.info('published %s days=%d materials=%d',info['generated'],len(days),len(best))
