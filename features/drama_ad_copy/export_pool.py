"""Send only changed, published generator pools to the business table."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import closing
from pathlib import Path

from . import catalog, copy_mysql
from . import library as lib


def reviewed_pairs():
    # Exact, previously approved import. The review file stays on the data disk.
    path = Path("/mnt/data-disk/drama-ad-copy/acceptance/reviewed-v2-cc29c5fb.json")
    if not path.exists():
        return set()
    data = json.loads(path.read_bytes())
    return {
        (cid, p, x["title"], x["body"])
        for cid, pages in data.items()
        for p in lib.PLATFORMS
        for x in pages[p]
    }


def suffix(title, body):
    digest = hashlib.sha256(lib.encode([title, body]).encode()).hexdigest()
    return "v2-" + digest[:20]


def pairs(row, channel, reviewed):
    cid, lang = row["drama_id"], row["language"]
    result = []
    for i, x in enumerate(json.loads(row[channel])[: row["goal"]], 1):
        title, body = x["title"], x["body"]
        end = suffix(title, body) if x.get("edition") == 2 else str(i)
        source = "ai_reviewed" if (cid, channel, title, body) in reviewed else "ai"
        result.append(
            {"title": title, "body": body, "source": source, "copy_id": f"1479-{cid}-{lang}-{channel}-{end}"}
        )
    return result


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS copy_exports(
            drama INTEGER PRIMARY KEY, sent INTEGER NOT NULL DEFAULT 0,
            fb TEXT NOT NULL DEFAULT '', tt TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS copy_pending(
            drama INTEGER, platform TEXT, digest TEXT, expected TEXT, started INTEGER,
            PRIMARY KEY(drama,platform));
    """)


def confirm(db, drama, p, digest):
    with db:
        db.execute(f"UPDATE copy_exports SET {p}=? WHERE drama=?", (digest, drama))
        db.execute("DELETE FROM copy_pending WHERE drama=? AND platform=?", (drama, p))


def reconcile(db):
    # An interrupted commit could already be visible. Never replay it on a timer.
    for q in db.execute("""SELECT q.*,d.drama_id FROM copy_pending q
                          JOIN dramas d ON d.id=q.drama LIMIT 30""").fetchall():
        cid, p = q["drama_id"], q["platform"]
        if p not in lib.PLATFORMS or not lib.valid_id(cid):
            continue
        rows = catalog._query(f"""SELECT HEX(JSON_ARRAY(slot_no,copy_id))
            FROM ads_ai.drama_ad_copy FORCE INDEX(uq_copy_slot)
            WHERE product_id=1479 AND content_id IN {catalog._strings({cid})}
            AND platform='{p}' AND slot_no IS NOT NULL AND in_pool=1
            ORDER BY slot_no LIMIT 501""")
        if rows == json.loads(q["expected"]):
            confirm(db, q["drama"], p, q["digest"])


def push(db, limit=80, *, approved=None):
    reconcile(db)
    tasks = db.execute(
        """SELECT d.id FROM dramas d LEFT JOIN copy_exports e ON e.drama=d.id
        WHERE (nf+nt>0 OR e.drama IS NOT NULL) AND d.rev<>coalesce(e.sent,0)
        AND NOT EXISTS (SELECT 1 FROM copy_pending q WHERE q.drama=d.id)
        ORDER BY d.rev LIMIT ?""",
        (limit,),
    ).fetchall()
    if not tasks:
        return 0
    if approved is None:
        approved = reviewed_pairs()
    changed = 0
    with copy_mysql.writer() as conn:
        for item in tasks:
            row = db.execute("SELECT * FROM dramas WHERE id=?", (item[0],)).fetchone()
            with db:
                db.execute("INSERT OR IGNORE INTO copy_exports(drama) VALUES(?)", (row["id"],))
            old = db.execute("SELECT * FROM copy_exports WHERE drama=?", (row["id"],)).fetchone()
            for p in lib.PLATFORMS:
                batch = pairs(row, p, approved)
                digest = hashlib.sha256(lib.encode(batch).encode()).hexdigest()
                if old[p] == digest or (not old[p] and not batch):
                    continue
                expected = [[i, v["copy_id"]] for i, v in enumerate(batch, 1)]
                with db:
                    db.execute(
                        "INSERT INTO copy_pending VALUES (?,?,?,?,?)",
                        (row["id"], p, digest, lib.encode(expected), int(time.time())),
                    )
                copy_mysql.publish(conn, row["drama_id"], p, batch)
                confirm(db, row["id"], p, digest)
                changed += len(batch)
                # Avoid a burst of transactions on the shared writer at bootstrap.
                if len(batch) >= 100:
                    time.sleep(0.04)
            with db:
                db.execute("UPDATE copy_exports SET sent=? WHERE drama=?", (row["rev"], row["id"]))
    return changed


def remaining(db):
    return db.execute("""SELECT count(*) FROM dramas d LEFT JOIN copy_exports e ON e.drama=d.id
        WHERE (d.nf+d.nt>0 OR e.drama IS NOT NULL) AND d.rev<>coalesce(e.sent,0)""").fetchone()[0]


if __name__ == "__main__":
    with closing(lib.connect()) as database:
        initialize(database)
        try:
            for _ in range(16):
                n = push(database, 60)
                todo = remaining(database)
                print(lib.encode({"sent_pairs": n, "remaining": todo}), flush=True)
                if not todo or not n:
                    break
        except Exception as exc:
            print("copy_export_failed", type(exc).__name__, getattr(exc, "errno", None), flush=True)
            raise SystemExit(1) from None
