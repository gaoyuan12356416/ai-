"""Read active copies from ads_ai into the versioned HK delivery feed."""

from __future__ import annotations

import argparse
import json
import time
from contextlib import closing

from . import catalog, export_pool, generator
from . import library as lib

TABLE = "ads_ai.drama_ad_copy"
PAGE = 4000


def initialize(db):
    export_pool.initialize(db)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS copy_feed(
            cid TEXT PRIMARY KEY, fb TEXT DEFAULT '[]', tt TEXT DEFAULT '[]',
            seen TEXT DEFAULT '', dirty INTEGER DEFAULT 1, checked INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS feed_work ON copy_feed(dirty,checked);
    """)


def discover(db):
    # The read-only replica is the clock. Keyset pagination also handles
    # hundreds of records changed together by the same multi-row insert.
    stamp = max(0, lib.mark(db, "copy_poll") - 120)
    micros, key = stamp * 1000000, 0
    count = 0
    walk = int(lib.mark(db, "copy_walk"))
    while True:
        since = f"FROM_UNIXTIME({micros // 1000000}.{micros % 1000000:06d})"
        # Also walk a bounded slice of primary keys. This catches transactions
        # arriving behind the replica time watermark and backdated imports.
        sweep = (
            (
                f"""SELECT HEX(JSON_ARRAY('walk',id,content_id)) FROM {TABLE}
            FORCE INDEX(PRIMARY) WHERE id>{walk} AND product_id=1479 ORDER BY id LIMIT 1500""",
            )
            if not count
            else ()
        )
        rows = catalog._query(
            "SELECT HEX(JSON_ARRAY(UNIX_TIMESTAMP()))",
            *sweep,
            f"""SELECT HEX(JSON_ARRAY(id,content_id,CAST(UNIX_TIMESTAMP(updated_at)*1000000 AS UNSIGNED)))
            FROM {TABLE} FORCE INDEX(idx_copy_updated)
            WHERE product_id=1479 AND (updated_at>{since} OR (updated_at={since} AND id>{key}))
            ORDER BY updated_at,id LIMIT {PAGE}""",
        )
        if not count:
            until = int(rows[0][0])
            scanned = [r for r in rows[1:] if r[0] == "walk"]
            with db:
                db.executemany(
                    "INSERT OR IGNORE INTO copy_feed(cid) VALUES(?)",
                    ((r[2],) for r in scanned if lib.valid_id(r[2])),
                )
                lib.put_mark(db, "copy_walk", int(scanned[-1][1]) if len(scanned) == 1500 else 0)
        events = [r for r in rows[1:] if r[0] != "walk"]
        changes = {}
        for rid, cid, clock in events:
            if lib.valid_id(cid):
                changes[cid] = f"{int(clock):020d}-{int(rid):020d}"
        with db:
            db.executemany(
                """INSERT INTO copy_feed(cid,seen) VALUES(?,?)
                ON CONFLICT(cid) DO UPDATE SET seen=excluded.seen,dirty=1
                WHERE excluded.seen>copy_feed.seen""",
                changes.items(),
            )
        count += len(events)
        if len(events) < PAGE:
            break
        key, _, micros = events[-1]
        key, micros = int(key), int(micros)
    with db:
        lib.put_mark(db, "copy_poll", until)
    return count


def fetch(ids):
    """One complete indexed lookup for each bounded set of localized IDs."""
    if not ids:
        return []
    return catalog._query(f"""SELECT HEX(JSON_ARRAY(content_id,platform,source,title,body,
                                  copy_id,slot_no,id))
        FROM {TABLE} FORCE INDEX(uq_copy_slot) WHERE product_id=1479
        AND content_id IN {catalog._strings(ids)} AND in_pool=1 AND enabled=1""")


def assemble(cid, lang, rows):
    # Preserve old ordinal IDs independent of order. New external authors do
    # not need to generate an identifier, nor know our spend or slot scheme.
    result = {p: [] for p in lib.PLATFORMS}
    used = {p: set() for p in lib.PLATFORMS}
    skipped = 0
    for row in sorted(rows, key=lambda r: (r[6] is not None, r[6] or -r[7])):
        key, p, source, title, body, original, slot, rid = row
        if (
            key != cid
            or p not in result
            or not source
            or not source.strip()
            or not source.isprintable()
            or not all(
                value and value.isprintable() and generator._line(value, limit, p)
                for value, limit in ((title, generator.LIMITS[p][0]), (body, generator.LIMITS[p][1]))
            )
        ):
            skipped += 1
            continue
        if (title, body) in used[p] or len(result[p]) >= 500:
            skipped += 1
            continue
        used[p].add((title, body))
        prefix = f"1479-{cid}-{lang}-{p}-"
        pair_id = original or f"{prefix}db-{rid}"
        item = {"title": title, "body": body, "source": source, "copy_id": pair_id}
        if slot is None or pair_id.startswith(prefix + "v2-"):
            item["edition"] = 2
        result[p].append(item)
    return lib.encode(result["fb"]), lib.encode(result["tt"]), skipped


def bump(db, drama):
    # Keep one revision namespace. A delivery-only change must not re-export
    # the generator's old copy or mask a concurrent generator publication.
    rev = db.execute("SELECT rev FROM dramas WHERE id=?", (drama,)).fetchone()[0]
    new = db.execute("SELECT max(rev)+1 FROM dramas").fetchone()[0]
    db.execute("UPDATE dramas SET rev=? WHERE id=?", (new, drama))
    db.execute("UPDATE copy_exports SET sent=? WHERE drama=? AND sent=?", (new, drama, rev))


def materialize(db, ids, rows, now):
    grouped = {cid: [] for cid in ids}
    for r in rows:
        if r[0] in grouped:
            grouped[r[0]].append(r)
    changed = rejected = 0
    for cid, items in grouped.items():
        matches = db.execute("SELECT id,language FROM dramas WHERE drama_id=? LIMIT 2", (cid,)).fetchall()
        if len(matches) != 1:
            # A new external ID still follows the existing catalog lookup.
            if not matches and items:
                lib.queue_requests(db, [(cid, "")], now)
            with db:
                db.execute("UPDATE copy_feed SET checked=? WHERE cid=?", (now, cid))
            continue
        drama, lang = matches[0]
        fb, tt, invalid = assemble(cid, lang, items)
        rejected += invalid
        with db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT fb,tt FROM copy_feed WHERE cid=?", (cid,)).fetchone()
            if tuple(old) != (fb, tt):
                db.execute("UPDATE copy_feed SET fb=?,tt=? WHERE cid=?", (fb, tt, cid))
                if lib.mark(db, "copy_live"):
                    bump(db, drama)
                changed += 1
            db.execute("UPDATE copy_feed SET checked=?,dirty=0 WHERE cid=?", (now, cid))
    return changed, rejected


def refresh(db, *, bootstrap=False):
    events = discover(db)
    now = int(time.time())
    # Revisit a small number of old entries even without a changed timestamp,
    # to pick up hard deletions and arbitrarily delayed replica transactions.
    ids = [
        r[0]
        for r in db.execute(
            """SELECT cid FROM copy_feed
        WHERE dirty=1 AND checked<=? ORDER BY checked,cid LIMIT ?""",
            (now - 1, 10000 if bootstrap else 120),
        )
    ]
    if not bootstrap:
        ids.extend(
            r[0]
            for r in db.execute(
                """SELECT cid FROM copy_feed WHERE dirty=0 AND checked<?
                                                ORDER BY checked LIMIT 6""",
                (now - 1800,),
            )
        )
    changed = skipped = 0
    for i in range(0, len(ids), 32):
        batch = set(ids[i : i + 32])
        n, rejected = materialize(db, batch, fetch(batch), now)
        changed += n
        skipped += rejected
    return {"observed": events, "read": len(ids), "changed": changed, "filtered": skipped}


def audit(db):
    counts = {
        "live": lib.mark(db, "copy_live"),
        "pending": db.execute("SELECT count(*) FROM copy_pending").fetchone()[0],
        "unpublished": export_pool.remaining(db),
        "groups": 0,
        "missing": 0,
        "mismatched": 0,
        "fb": 0,
        "tt": 0,
    }
    approved = export_pool.reviewed_pairs()
    for row in db.execute("""SELECT d.*,f.fb AS published_fb,f.tt AS published_tt FROM dramas d
          LEFT JOIN copy_feed f ON f.cid=d.drama_id WHERE d.nf+d.nt>0"""):
        counts["groups"] += 1
        for p in lib.PLATFORMS:
            actual = json.loads(row["published_" + p] or "[]")
            counts[p] += len(actual)
            ready = {x["copy_id"]: x for x in actual}
            for pair in export_pool.pairs(row, p, approved):
                other = ready.get(pair["copy_id"])
                if not other:
                    counts["missing"] += 1
                elif any(v != other.get(k) for k, v in pair.items()):
                    counts["mismatched"] += 1
    return counts


def switch(db, live):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if bool(lib.mark(db, "copy_live")) == live:
            return
        if live and not lib.mark(db, "copy_poll"):
            raise RuntimeError("copy_feed_not_loaded")
        if (
            live
            and db.execute("""SELECT 1 FROM dramas d LEFT JOIN copy_feed f ON f.cid=d.drama_id
            WHERE d.nf+d.nt>0 AND coalesce(f.checked,0)=0 LIMIT 1""").fetchone()
        ):
            raise RuntimeError("waiting_for_initial_copy_readback")
        # Re-announce populated snapshots in either direction. HK never has
        # to clear its pull cursor or clear the active cache on rollback.
        ids = db.execute("""SELECT d.id FROM dramas d LEFT JOIN copy_feed f ON f.cid=d.drama_id
            WHERE d.nf+d.nt>0 OR f.fb<>'[]' OR f.tt<>'[]'""").fetchall()
        for row in ids:
            bump(db, row[0])
        lib.put_mark(db, "copy_live", int(live))


def run(db):
    outcome = {}
    try:
        outcome["published"] = export_pool.push(db)
    except Exception as exc:  # noqa: BLE001 - a failed writer must not delay independent manual content
        outcome["write_error"] = type(exc).__name__
    # Imported copies and operator changes remain independent of AI export.
    outcome.update(refresh(db))
    outcome["pending"] = db.execute("SELECT count(*) FROM copy_pending").fetchone()[0]
    return outcome


def main():
    args = argparse.ArgumentParser()
    args.add_argument("action", choices=["load", "tick", "audit", "enable", "rollback"])
    action = args.parse_args().action
    with closing(lib.connect()) as db:
        initialize(db)
        if action == "load":
            result = refresh(db, bootstrap=True)
        elif action == "audit":
            result = audit(db)
        elif action == "tick":
            result = run(db)
        else:
            switch(db, action == "enable")
            result = {"live": lib.mark(db, "copy_live")}
        print(lib.encode(result), flush=True)
        if result.get("write_error"):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
