"""Replay a bounded slice of the immutable public registry. No ID allocation."""
from collections import Counter
from contextlib import closing
from pathlib import Path
from argparse import ArgumentParser
import json,sqlite3,os
from links import DB,PUBLIC,DISK,address,wrapper,digest,h5_body,mobo_routes,write_public,locate

def project(after=0,verify=False):
    totals=Counter()
    failures=[]
    with closing(sqlite3.connect(DB.resolve().as_uri()+'?mode=ro',uri=True,timeout=8)) as db:
        routes=mobo_routes(db)
        limit=db.execute('SELECT IFNULL(MAX(rowid),0) FROM paths').fetchone()[0]
        last=after
        sql="""SELECT p.rowid,p.path,p.identity,p.body_sha,l.site,l.dp,l.public,l.original
                 FROM paths p JOIN links l ON l.identity=p.identity
                 WHERE p.rowid>? AND p.rowid<=? ORDER BY p.rowid LIMIT 2000"""
        while last<limit:
            batch=db.execute(sql,(last,limit)).fetchall()
            if not batch:raise ValueError('registry join incomplete')
            for last,path,identity,sha,site,dp,cid,old in batch:
                try:
                    if locate(path)[1]!=site:raise ValueError('site')
                    rel=path[1:]
                    regular=PUBLIC/rel
                    alt=PUBLIC/'alt'/rel
                    if identity in routes:
                        if alt.exists() or regular.read_bytes()!=wrapper(routes[identity]):raise ValueError('mobo')
                        totals['mobo']+=1
                        continue
                    source=wrapper(address(site,cid,dp))
                    if digest(source)!=sha or regular.read_bytes()!=source:raise ValueError('primary')
                    data=h5_body(dp,cid)
                    if not verify:
                        totals['created']+=write_public('/alt'+path,data)
                    if alt.read_bytes()!=data:raise ValueError('variant')
                    totals[site]+=1
                    totals['changed_id' if cid!=old else 'same_id']+=1
                except Exception as exc:
                    totals['errors']+=1
                    if len(failures)<10:failures.append((path,type(exc).__name__))
            if last%40000==0:print('at',last,dict(totals),flush=True)
        if sum(totals[key] for key in ('mobo','same_id','changed_id','errors'))!=db.execute('SELECT count(*) FROM paths WHERE rowid>? AND rowid<=?',(after,limit)).fetchone()[0]:
            raise ValueError('incomplete path projection')
    print(json.dumps(dict(after=after,through=limit,counts=totals,failures=failures)),flush=True)
    return totals['errors']==0

if __name__=='__main__':
    ap=ArgumentParser()
    ap.add_argument('--after',type=int,default=0)
    ap.add_argument('--verify',action='store_true')
    args=ap.parse_args()
    if not os.path.ismount(DISK):raise SystemExit('data mount unavailable')
    os.umask(0o027)
    raise SystemExit(0 if project(args.after,args.verify) else 1)
