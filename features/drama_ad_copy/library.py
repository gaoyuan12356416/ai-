"""SQLite inventory owned by one generator. No ad writes, reservations or usage counters."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
CPU = Path("/mnt/data-disk/drama-ad-copy/state/library.sqlite3")
HK = Path("/data/drama-ad-copy/state/local.sqlite3")
PLATFORMS = ("fb", "tt")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def language(value):
    return str(value or "").strip().lower().replace("_", "-")


def valid_id(cid):
    return (
        isinstance(cid, str)
        and 1 <= len(cid) <= 128
        and cid.isascii()
        and cid.isprintable()
        and not any(c.isspace() for c in cid)
    )


def valid(cid, lang):
    return (
        valid_id(cid)
        and isinstance(lang, str)
        and bool(re.fullmatch("[a-z]{2,8}(-[a-z0-9]{1,8}){0,3}", lang))
    )


def local_day(stamp):
    return datetime.fromtimestamp(stamp, CST).date().isoformat()


def target(cents):
    return min(500, 100 + 10 * (max(0, cents) // 100000))


def norm(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def connect(path=CPU, init=False):
    if init:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(str(path), timeout=5)
    db.row_factory = sqlite3.Row
    if init:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS dramas(
                id INTEGER PRIMARY KEY, drama_id TEXT NOT NULL, language TEXT NOT NULL,
                name TEXT NOT NULL, description TEXT NOT NULL, labels TEXT NOT NULL,
                added INTEGER NOT NULL, baseline INTEGER DEFAULT 0, priority INTEGER DEFAULT 1, heat REAL DEFAULT 0,
                rev INTEGER NOT NULL UNIQUE, fb TEXT DEFAULT '[]', tt TEXT DEFAULT '[]',
                nf INTEGER DEFAULT 0, nt INTEGER DEFAULT 0, goal INTEGER DEFAULT 100,
                retry_at INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, last_error TEXT,
                UNIQUE(drama_id,language));
            CREATE INDEX IF NOT EXISTS work_order ON dramas(priority DESC, (nf+nt=0) DESC, heat DESC, added DESC, id)
                WHERE (nf<goal OR nt<goal) AND description<>'' AND name<>'';
            CREATE TABLE IF NOT EXISTS spend(
                day TEXT, drama_id TEXT, cents INTEGER, PRIMARY KEY(day,drama_id));
            CREATE INDEX IF NOT EXISTS spend_drama ON spend(drama_id,day);
            CREATE TABLE IF NOT EXISTS wants(
                drama_id TEXT, language TEXT, asked INTEGER, PRIMARY KEY(drama_id,language));
            CREATE TABLE IF NOT EXISTS marks(k TEXT PRIMARY KEY, v INTEGER);
        """)
    return db


def mark(db, key):
    row = db.execute("SELECT v FROM marks WHERE k=?", (key,)).fetchone()
    return row[0] if row else 0


def put_mark(db, key, value):
    db.execute("INSERT OR REPLACE INTO marks VALUES (?,?)", (key, int(value)))


def upsert(db, dramas, now):
    # Single metadata writer. Keep each revision monotonic for incremental HK fetches.
    n = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        rev = db.execute("SELECT coalesce(max(rev),0) FROM dramas").fetchone()[0]
        for d in dramas:
            cid, lang = d.get("drama_id"), language(d.get("language"))
            if not valid(cid, lang):
                continue
            name = str(d.get("name") or "").strip()[:256]
            desc = str(d.get("description") or "").strip()[:5400]
            labels = str(d.get("labels") or "")[:600]
            prio = int(d.get("priority") or 1)
            heat = float(d.get("spend_7d") or 0)
            rev += 1
            n += db.execute(
                """
                INSERT INTO dramas(drama_id,language,name,description,labels,added,priority,heat,rev,baseline)
                VALUES (?,?,?,?,?,?,?,?,?,coalesce((SELECT cents FROM spend WHERE day=? AND drama_id=?),0))
                ON CONFLICT(drama_id,language) DO UPDATE SET
                name=coalesce(nullif(excluded.name,''),name),
                description=coalesce(nullif(excluded.description,''),description),
                labels=coalesce(nullif(excluded.labels,''),labels),
                rev=CASE WHEN excluded.name<>'' AND excluded.name<>name THEN excluded.rev ELSE rev END,
                retry_at=CASE WHEN excluded.description<>'' AND description='' THEN 0 ELSE retry_at END,
                priority=max(priority,excluded.priority),heat=max(heat,excluded.heat)
                """,
                (cid, lang, name, desc, labels, now, prio, heat, rev, local_day(now), cid),
            ).rowcount
    return n


def update_spend(db, reports):
    """Replace by report date, never accumulate snapshots of the same day."""
    from decimal import ROUND_HALF_UP, Decimal

    with db:
        for day, amounts in reports.items():
            db.executemany(
                "INSERT OR REPLACE INTO spend VALUES (?,?,?)",
                (
                    (day, cid, int((Decimal(str(amount)) * 100).quantize(1, rounding=ROUND_HALF_UP)))
                    for cid, amount in amounts.items()
                ),
            )
        # Explicit +08 offset matches local_day on both hosts. Never delete accepted copy.
        goals = [
            (target(row[1]), row[0])
            for row in db.execute("""
            SELECT d.id,coalesce(sum(s.cents),0)-d.baseline FROM dramas d LEFT JOIN spend s
            ON s.drama_id=d.drama_id AND s.day>=date(d.added,'unixepoch','+8 hours')
            GROUP BY d.id""")
        ]
        # Republish changed targets even when the worker already has enough
        # approved pairs from an earlier version of a corrected report.
        db.executemany(
            "UPDATE dramas SET goal=?, rev=(SELECT max(rev)+1 FROM dramas) WHERE id=? AND goal<>?",
            ((g, i, g) for g, i in goals),
        )


def next_job(db, now):
    # A large historical import should not hold up today's new shows. Misses
    # from publishers and paid top-ups are always first. Interleave the hot
    # list with recent ingests and older unfinished batches.
    eligible = """SELECT id FROM dramas WHERE (nf<goal OR nt<goal)
                    AND retry_at<=? AND description<>'' AND name<>'' """
    slot = mark(db, "work_cursor") % 4
    urgent = db.execute(
        eligible + "AND (priority=9 OR goal>100) ORDER BY priority DESC,heat DESC LIMIT 1", (now,)
    ).fetchone()
    if urgent:
        item = urgent
    else:
        order = (
            "priority DESC, (nf+nt=0) DESC, heat DESC, added DESC, id",
            "added DESC, priority DESC, id",
            "priority DESC, heat DESC, added DESC, id",
            "added, id",
        )[slot]
        item = db.execute(eligible + "ORDER BY " + order + " LIMIT 1", (now,)).fetchone()
    if item:
        return db.execute("SELECT * FROM dramas WHERE id=?", (item[0],)).fetchone()
    return None


def accept(db, row, fresh, now, error="no_valid_copy", delay=0):
    """Merge partial batches against the current target inside a short transaction."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        active = db.execute("SELECT * FROM dramas WHERE id=?", (row["id"],)).fetchone()
        pools, count = {}, 0
        for key in PLATFORMS:
            pool = json.loads(active[key])
            pools[key] = pool
            seen = {(norm(e["title"]), norm(e["body"])) for e in pool}
            for item in fresh.get(key, []):
                if len(pool) >= active["goal"]:
                    break
                title, body = item["title"].strip(), item["body"].strip()
                fp = (norm(title), norm(body))
                if fp in seen or not all(fp):
                    continue
                seen.add(fp)
                pool.append({"title": title, "body": body})
                count += 1
        if count:
            db.execute(
                """UPDATE dramas SET rev=(SELECT max(rev)+1 FROM dramas),fb=?,tt=?,
                       nf=?,nt=?,failures=0,last_error=NULL,retry_at=0 WHERE id=?""",
                (encode(pools["fb"]), encode(pools["tt"]), len(pools["fb"]), len(pools["tt"]), row["id"]),
            )
        else:
            seconds = max(delay, min(3600, 60 * 2 ** min(6, active["failures"])))
            db.execute(
                "UPDATE dramas SET failures=failures+1,last_error=?,retry_at=? WHERE id=?",
                (error[:120], int(now + seconds), row["id"]),
            )
        return count


def queue_requests(db, requested, now):
    with db:
        for cid, lang in requested:
            if not (valid_id(cid) if lang == "" else valid(cid, lang)):
                continue
            # An unknown language on an HK miss is resolved from metadata only.
            matches = db.execute(
                "SELECT id,name,description FROM dramas WHERE drama_id=? LIMIT 2", (cid,)
            ).fetchall()
            if len(matches) == 1:
                row = matches[0]
                db.execute("UPDATE dramas SET priority=9 WHERE id=?", (row["id"],))
                if row["name"] and row["description"]:
                    continue
            db.execute("INSERT OR IGNORE INTO wants VALUES (?,?,?)", (cid, lang, now))
