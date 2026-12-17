"""Read frozen ledgers and immutable sources. Never alter a publication or click a link."""
from collections import Counter
from contextlib import closing
from argparse import ArgumentParser
import json
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from links import (STATE, PUBLIC, DISK, ROOT, DB, Source, inventory, source, read_original,
                   render, mobo_routes, digest, assign, bind, connect, write_public, locate, materialize)

FB=DISK/'fb-auto-post-publisher/fb-auto-post.sqlite3'
TT=DISK/'tt-post-publisher/tt-post.sqlite3'
YT=Path('/root/drama_material_service/data/drama_material_jobs.sqlite3')
LEDGERS=[
    ('x','2116',Path('/var/lib/x-post-automation/accounts.sqlite3'),'x_post_publish_log','id','queue_id'),
    ('tag','2116',DISK/'x-tag-publisher/posts.sqlite3','x_post_publish_log','id','queue_id'),
    ('shared','2116',DISK/'x-shared-short-links/links.sqlite3','short_link','id','id'),
    ('tt','2250',TT,'tt_post_queue','id','id'),
    ('test','2250',TT,'tt_post_direct_test','id','id'),
    ('code','2250',TT,'tt_post_code_route','queue_id','queue_id'),
    ('youtube','2284',YT,'drama_material_short_link','id','job_id'),
    ('shorts','2284',YT,'youtube_shorts_code','code','task_id'),
    ('video','2310',FB,'fb_video_link','id','task_id'),
    ('video-task','2310',FB,'fb_video_task','task_id','task_id'),
    ('fb','2310',FB,'fb_auto_task','id','id'),
]


def rows(path,table,key,task,kind):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=8)) as db:
        col="''" if kind in ('code','shorts','shared') else 'short_url'
        # Drop the read snapshot between chunks on the active multi-GB publisher ledger.
        last=0
        while True:
            batch=db.execute(f"SELECT rowid,{key},{task},{col},long_url FROM {table} WHERE rowid>? ORDER BY rowid LIMIT 4096",(last,)).fetchall()
            if not batch:
                break
            last=batch[-1][0]
            yield from batch


def collect():
    records,files,bindings={}, {}, {}
    errors=[];stats=Counter()
    def remember(r):
        prev=records.setdefault(r.identity,r)
        if prev[:7]!=r[:7]:
            raise ValueError('conflicting sources')
    for kind,site,path,table,key,task in LEDGERS:
        for row,link,tid,short,url in rows(path,table,key,task,kind):
            if not url or '/m/' in (short or ''):
                continue
            try:
                r=source(url,site)
                if kind in ('x','tag','tt','fb','video','shorts','video-task') and r.original!=str(tid):
                    raise ValueError('task identity mismatch')
                remember(r)
                if kind=='shared':
                    short='/s/'+str(link)
                if short:
                    path_key=urlsplit(short).path
                    if bindings.setdefault(path_key,r.identity)!=r.identity:
                        raise ValueError('ledger binding conflict')
                stats[kind]+=1
            except ValueError as e:
                errors.append([kind,str(link),str(e)[:65]])
        print('ledger',kind,stats[kind],len(errors),flush=True)
    for key,path,site in inventory():
        try:
            if locate(key)!=(path,site):
                raise ValueError('invalid path')
            r,sha=read_original(path,site)
            if bindings.get(key,r.identity)!=r.identity:
                raise ValueError('wrong binding')
            if r.identity not in records:
                stats['wrapper_without_ledger']+=1
            remember(r)
            files[key]=(r.identity,sha)
        except (ValueError,OSError) as e:
            errors.append([key,type(e).__name__,str(e)[:60]])
        if len(files)%40000==0:
            print('sources',len(files),flush=True)
    counts=Counter(r.original[:32] for r in records.values())
    stats.update(identities=len(records),wrappers=len(files),collisions=sum(1 for n in counts.values() if n>1),
                 colliding_tasks=sum(n for n in counts.values() if n>1),without_file=len(bindings.keys()-files.keys()))
    return records,files,counts,stats,errors


def seed(apply):
    records,files,counts,stats,errors=collect()
    print(json.dumps(stats),len(errors),errors[:8],flush=True)
    audit=ROOT/'audit'
    audit.mkdir(mode=0o700,exist_ok=True)
    out=audit/('scan-'+str(time.time_ns())+'.json')
    out.write_text(json.dumps(dict(stats=stats,errors=errors,duplicates={k:v for k,v in counts.items() if v>1})))
    if not apply or errors:
        return not errors
    STATE.mkdir(exist_ok=True)
    PUBLIC.mkdir(exist_ok=True)
    with closing(connect(init=True)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            # Block all old ambiguous values, including YouTube storage prefixes.
            db.executemany('INSERT OR IGNORE INTO reserved VALUES(?)',((k,) for k,v in counts.items() if v>1))
            routes=mobo_routes(db)
            ids={k:assign(db,r,collision=counts[r.original[:32]]>1) for k,r in records.items()}
            print('reserved',len(ids),'unique',len(set(ids.values())),flush=True)
            for path,(key,sha) in files.items():
                r=records[key]
                body=render(r,ids[key],routes)
                bind(db,path,key,sha,digest(body))
            db.execute("INSERT OR IGNORE INTO meta VALUES('seed',?)",(int(time.time()),))
        n=0
        for i,(path,(key,sha)) in enumerate(files.items(),1):
            r=records[key]
            body=render(r,ids[key],routes)
            n+=write_public(path,body)
            if i%40000==0:print('rendered',i,n,flush=True)
        print('created',n,'reused',len(files)-n,flush=True)
        print('integrity',db.execute("PRAGMA quick_check").fetchone()[0])
        with closing(sqlite3.connect(audit/'pre-activation.sqlite3')) as backup:
            db.backup(backup)
    return True


def verify():
    failures=[]
    totals=Counter()
    with closing(connect()) as db:
        assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        assert not db.execute('pragma foreign_key_check').fetchall()
        routes=mobo_routes(db)
        expected={r['path']:r for r in db.execute('SELECT * FROM paths JOIN links USING(identity)')}
        # Hold a stable publication cut. Concurrent additions are the next delta, not corruption.
        missing=set()
        for path,original,site in inventory():
            if path not in expected:
                missing.add(path)
                continue
            try:
                r,sha=read_original(original,site)
                row=expected.pop(path)
                body=(PUBLIC/path[1:]).read_bytes()
                if not (r.identity==row['identity'] and sha==row['source_sha'] and digest(body)==row['body_sha']
                        and body==render(r,row['public'],routes) and row['site']==site):
                    raise ValueError('integrity')
                totals[site]+=1
            except (KeyError,ValueError,OSError) as e:
                failures.append((path,type(e).__name__))
        for path in missing:
            try:
                original,site=locate(path)
                r,sha=read_original(original,site)
                row=db.execute('SELECT * FROM paths JOIN links USING(identity) WHERE path=?',(path,)).fetchone()
                if not row:
                    # The loopback miss handler is the regular, synchronous new-link writer.
                    from urllib.request import urlopen
                    with urlopen('http://127.0.0.1:18968'+path,timeout=12) as response:
                        response.read()
                    row=db.execute('SELECT * FROM paths JOIN links USING(identity) WHERE path=?',(path,)).fetchone()
                body=(PUBLIC/path[1:]).read_bytes()
                if not (row and r.identity==row['identity'] and sha==row['source_sha'] and digest(body)==row['body_sha']
                        and body==render(r,row['public'],routes) and row['site']==site):
                    raise ValueError('delta integrity')
                totals[site]+=1
            except (KeyError,ValueError,OSError) as e:
                failures.append((path,type(e).__name__))
        print('verified',dict(totals),'rescan',len(failures),failures[:8],'obsolete',len(expected),flush=True)
        print('registry',tuple(db.execute("SELECT count(*),count(distinct public),count(distinct alias),sum(public<>original) FROM links").fetchone()))
    return not (failures or expected)


def tail():
    with closing(connect()) as db:
        known=set(row[0] for row in db.execute('SELECT path FROM paths'))
        n=0;errors=0
        for path,_,_ in inventory():
            if path not in known:
                try:
                    materialize(db,path)
                    n+=1
                except Exception as exc:
                    print('failed',path,type(exc).__name__,flush=True)
                    errors+=1
        print('added',n,'errors',errors)
    return not errors


if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('mode',choices=['scan','seed','verify','tail'])
    opt=parser.parse_args()
    if not os.path.ismount(DISK):
        raise SystemExit('data mount unavailable')
    os.umask(0o027)
    ok=verify() if opt.mode=='verify' else tail() if opt.mode=='tail' else seed(opt.mode=='seed')
    raise SystemExit(0 if ok else 1)
