"""One-time local reclassification of the 2026-12-22 Facebook receipts verified via 913."""
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from engine import BASE, ledger, source
from install import BACK, LIVE, SRC

# Freeze both the original ledger keys and the independent readback report
# (Page, comment, post, reply flag, domain). No Page IDs or credentials in git.
CUTOFF=1797910986
KEYS="57448042f84777e271853277fa76fefae716b010f1cbbc5d5ed2a41ac8c69ce4"
REPORT="e4b62fcd9763eb851c10ca1ae2a669541b689f885113f1d1ab4aa534d53ba6bd"

def digest(rows):
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()

def scope(snapshot):
    rows=snapshot.execute("""select account,cid,fingerprint,post,parent,domain,updated,published,version
        from events where state='failed' and reason='hide_permission' and updated<=?
        order by account,cid""",(CUTOFF,)).fetchall()
    if (len(rows)!=1102 or digest([r[:3] for r in rows])!=KEYS or
        digest([[r[0],r[1],r[3],bool(r[4]),r[5]] for r in rows])!=REPORT):
        raise RuntimeError("snapshot does not match the verified 913 report")
    return rows

def classify(db,rows,apply):
    counts=Counter()
    db.execute("begin immediate" if apply else "begin")
    with db:
        for row in rows:
            target="own_reply" if row[4] else "own_comment"
            # check_at can advance during a read-only retry. Keep the original
            # reason, event time, rule version, fingerprint and display data intact.
            current=db.execute("""select state,reason,fingerprint,post,parent,domain,updated,published,version
                from events where account=? and cid=?""",row[:2]).fetchone()
            if not current or current[1:]!=("hide_permission",*row[2:]):
                counts["changed"]+=1
            elif current[0]==target:
                counts["already"]+=1
            elif current[0]=="failed":
                if apply:
                    db.execute("""update events set state=?,check_at=0
                        where account=? and cid=? and state='failed' and reason='hide_permission'""",
                        (target,*row[:2]))
                counts[target]+=1
            else:
                counts["changed"]+=1
    return dict(counts)

if __name__=="__main__":
    action,folder=sys.argv[1:]
    dest=Path(folder).resolve()
    if (action not in ("check","apply") or LIVE.resolve()!=SRC or dest.parent!=BACK or
        (dest/"new").read_text()!=SRC.name or (dest/"scope").read_text()!="fb-owner"):
        raise RuntimeError("wrong release or backup")
    with closing(sqlite3.connect((dest/"fb.sqlite3").as_uri()+"?mode=ro&immutable=1",uri=True)) as snap:
        rows=scope(snap)
    write=action=="apply"
    with closing(ledger("fb") if write else source(BASE/"fb"/"events.sqlite3")) as db:
        print(action,classify(db,rows,write))
