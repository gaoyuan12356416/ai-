"""HK reads deltas over the existing, pinned, forced-command connection."""

from __future__ import annotations

import gzip
import json
import sqlite3
import subprocess
import sys
import time
import unicodedata
from contextlib import closing

from .library import CPU, HK, connect, encode, mark, queue_requests

SSH = [
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "IdentitiesOnly=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=5",
    "-o",
    "UserKnownHostsFile=/etc/ai-backend-offload/known_hosts",
    "-i",
    "/etc/fb-page-assignment-v2/catalog_ed25519",
    "root@43.166.187.96",
    "drama-ad-copies",
]


def exchange(db, req):
    after, needs = req["after"], req["needs"]
    if type(after) is not int or not 0 <= after < 2**63 or not isinstance(needs, list) or len(needs) > 100:
        raise ValueError("invalid_sync")
    if needs:
        queue_requests(db, needs, int(time.time()))
    # Read the routing flag and pool under one SQLite snapshot. A switch
    # cannot send old data with a cursor from the new feed, or vice versa.
    if db.in_transaction:
        return _feed(db, after)
    db.execute("BEGIN")
    try:
        return _feed(db, after)
    finally:
        db.rollback()


def _feed(db, after):
    result, size = [], 0
    # Revisions are monotone and never deleted. If a row changes during a fetch
    # it moves to a higher revision and will be seen again on the next page.
    if mark(db, "copy_live"):
        sql = """
          SELECT d.rev,d.drama_id,d.language,d.name,coalesce(f.fb,'[]'),coalesce(f.tt,'[]'),0,0,d.goal
            FROM dramas d LEFT JOIN copy_feed f ON d.drama_id=f.cid
           WHERE d.rev>? ORDER BY d.rev LIMIT 1500
        """
    else:
        sql = """
          SELECT rev,drama_id,language,name,fb,tt,nf,nt,goal FROM dramas WHERE rev>? ORDER BY rev LIMIT 1500
        """
    for row in db.execute(sql, (after,)):
        # Keep unused surplus on CPU, preserving pair IDs on later top-ups.
        rev, cid, lang, name, fb, tt, nf, nt, goal = row
        if nf > goal:
            fb = encode(json.loads(fb)[:goal])
        if nt > goal:
            tt = encode(json.loads(tt)[:goal])
        # Compose decomposed Hangul before the HK template checks the script.
        # Keep the source catalog, generated pairs and copy identifiers intact.
        result.append((rev, cid, lang, unicodedata.normalize("NFC", name), fb, tt))
        size += len(fb) + len(tt)
        if size > 2500000:
            break
    return result


def local(path=HK):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(str(path), timeout=3)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS local_pool(
            drama_id TEXT, language TEXT, name TEXT, fb TEXT, tt TEXT, rev INTEGER,
            PRIMARY KEY(drama_id, language));
        CREATE INDEX IF NOT EXISTS local_revision ON local_pool(rev);
        CREATE TABLE IF NOT EXISTS misses(drama_id TEXT,language TEXT,asked INTEGER,
            PRIMARY KEY(drama_id,language));
    """)
    return db


def fetch(request):
    reply = subprocess.check_output(SSH, input=encode(request).encode(), timeout=45)
    return json.loads(gzip.decompress(reply))


def pull(db, fetcher=fetch):
    total = 0
    for _ in range(12):
        after = db.execute("SELECT coalesce(max(rev),0) FROM local_pool").fetchone()[0]
        requests = db.execute("SELECT drama_id,language FROM misses ORDER BY asked LIMIT 100").fetchall()
        rows = fetcher({"after": after, "needs": requests})
        with db:
            for rev, cid, lang, name, fb, tt in rows:
                if rev <= after:
                    raise ValueError("invalid_revision")
                db.execute(
                    "INSERT OR REPLACE INTO local_pool VALUES(?,?,?,?,?,?)", (cid, lang, name, fb, tt, rev)
                )
                after = rev
            db.executemany("DELETE FROM misses WHERE drama_id=? AND language=?", requests)
        total += len(rows)
        if len(rows) < 1500 and len(requests) < 100 and sum(len(x[4]) + len(x[5]) for x in rows) < 2500000:
            break
    return total


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        with closing(connect(CPU)) as cpu:
            result = exchange(cpu, json.loads(sys.stdin.buffer.read(65537)))
            sys.stdout.buffer.write(gzip.compress(encode(result).encode(), compresslevel=2))
    elif sys.argv[1:] == ["pull"]:
        with closing(local()) as hk:
            print("copy_pool_changes", pull(hk))
    else:
        raise SystemExit("use serve or pull")
