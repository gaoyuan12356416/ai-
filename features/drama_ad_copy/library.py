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
STARTER = 10
DAY = 86400
LAUNCH_MARGIN = 15 * 60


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
            CREATE TABLE IF NOT EXISTS launches(
                drama_id TEXT PRIMARY KEY, created INTEGER NOT NULL DEFAULT 0,
                published INTEGER NOT NULL DEFAULT 0, scheduled INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS copy_rotation(
                drama INTEGER, platform TEXT, original TEXT NOT NULL, staged TEXT,
                PRIMARY KEY(drama,platform));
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
            created = int(d.get("created") or 0)
            if created >= now - DAY and created > 0:
                db.execute(
                    """INSERT INTO launches(drama_id, created) VALUES (?,?)
                    ON CONFLICT(drama_id) DO UPDATE SET created=max(created,excluded.created)""",
                    (cid, created),
                )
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


def prepare_rotation(db):
    """Snapshot populated legacy sides once, after draining the original worker."""
    if mark(db, "edition2"):
        return 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        queued = 0
        for key in PLATFORMS:
            queued += db.execute(
                f"""
                INSERT OR IGNORE INTO copy_rotation(drama,platform,original,staged)
                SELECT id,?,{key},'[]' FROM dramas
                WHERE {key}<>'[]' AND json_extract({key},'$[0].edition') IS NOT 2
            """,
                (key,),
            ).rowcount
        put_mark(db, "edition2", 1)
    return queued


def _publish(db, drama, key, raw, size):
    # Legacy ordinals are immutable. A rollback is a new release, never a
    # rewind of the HK cursor, spend history, or the other channel's pool.
    counter = {"fb": "nf", "tt": "nt"}[key]
    db.execute(
        f"UPDATE dramas SET {key}=?,{counter}=?,rev=(SELECT max(rev)+1 FROM dramas) WHERE id=?",
        (raw, size, drama),
    )


def rollback_rotation(db):
    """With the worker drained, restore only switched sides. Retain v2 for resumption."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT drama,platform FROM copy_rotation WHERE staged IS NULL").fetchall()
        for drama, key in rows:
            current = db.execute("SELECT * FROM dramas WHERE id=?", (drama,)).fetchone()
            old = db.execute(
                "SELECT original FROM copy_rotation WHERE drama=? AND platform=?", (drama, key)
            ).fetchone()[0]
            db.execute(
                "UPDATE copy_rotation SET staged=? WHERE drama=? AND platform=?",
                (current[key], drama, key),
            )
            _publish(db, drama, key, old, len(json.loads(old)))
    return len(rows)


def staged_pools(db, drama):
    # Non-NULL staged means the original is still being served for this side.
    return dict(
        db.execute("SELECT platform,staged FROM copy_rotation WHERE drama=? AND staged IS NOT NULL", (drama,))
    )


def record_launches(db, launches, now):
    """Refresh the time windows without changing inventory, revisions or spend baselines."""
    with db:
        # A concurrent minute-level discovery may already have inserted a newer creation.
        db.execute("DELETE FROM launches WHERE created<?", (now - DAY,))
        db.execute("UPDATE launches SET published=0,scheduled=0 WHERE published<>0 OR scheduled<>0")
        db.executemany(
            """INSERT INTO launches(drama_id,created,published,scheduled) VALUES (?,?,?,?)
               ON CONFLICT(drama_id) DO UPDATE SET created=max(created,excluded.created),
                   published=excluded.published,scheduled=excluded.scheduled""",
            ((cid, *timestamps) for cid, timestamps in launches.items()),
        )
        put_mark(db, "launch_scan", now)


def starter_jobs(db, now, slot):
    """Favor first usable pairs. Time-sensitive rankings expire even if discovery is down."""
    # The launch and creation clocks are independent. A newly published drama
    # may have entered the source catalog weeks before its first release.
    rules = {
        "live": "released DESC, soon DESC, arrived DESC",
        "scheduled": "soon DESC, released DESC, arrived DESC",
        "new": "arrived DESC, released DESC, soon DESC",
        "paid": "heat DESC, priority DESC, released DESC",
    }
    lane = ("live", "scheduled", "live", "new", "live", "paid", "new", "scheduled")[slot % 8]
    ids = db.execute(
        f"""SELECT d.id,
            CASE WHEN (nf=0 OR nt=0) AND (scheduled BETWEEN :since AND :until
                         OR published BETWEEN :since AND :now) THEN 1 ELSE 0 END AS urgent,
            CASE WHEN published BETWEEN :week AND :now THEN published ELSE 0 END AS released,
            CASE WHEN scheduled BETWEEN :since AND :tomorrow THEN :tomorrow+1-scheduled ELSE 0 END AS soon,
            CASE WHEN created>=:yesterday THEN created ELSE 0 END AS arrived
            FROM dramas d LEFT JOIN launches l ON d.drama_id=l.drama_id
            WHERE (nf<:n OR nt<:n) AND retry_at<=:now AND description<>'' AND name<>''
            ORDER BY (priority=9) DESC, urgent DESC, {rules[lane]}, priority DESC, heat DESC, d.drama_id
            LIMIT 4""",
        {
            "now": now,
            "week": now - 7 * DAY,
            "tomorrow": now + DAY,
            "yesterday": now - DAY,
            "since": now - LAUNCH_MARGIN,
            "until": now + LAUNCH_MARGIN,
            "n": STARTER,
        },
    ).fetchall()
    return [
        db.execute("SELECT *, ? AS urgent FROM dramas WHERE id=?", (row["urgent"], row["id"])).fetchone()
        for row in ids
    ]


def plan_batch(db, now):
    slot = mark(db, "work_cursor") % 8
    first = starter_jobs(db, now, slot)
    # Keep completing orders and rolling over old stock even while importing
    # several days of first releases. A miss at queue creation takes precedence.
    # An empty side near launch also preempts ordinary top-ups. Partial but
    # usable stock on both sides goes back to the normal rotation.
    if first and (slot not in (2, 6) or first[0]["priority"] == 9 or first[0]["urgent"]):
        return first, True
    full = next_job(db, now, covered=True)
    return ([full], False) if full else (first, True)


def next_job(db, now, *, covered=False):
    # Five of eight turns favor requests and paid top-ups. Reserve the other
    # turns for first coverage, older unfinished titles and complete old pools.
    pending = "id IN (SELECT drama FROM copy_rotation WHERE staged IS NOT NULL)"
    stocked = f"AND nf>={STARTER} AND nt>={STARTER}" if covered else ""
    slot = mark(db, "work_cursor") % 8
    orders = {
        1: "(nf=0 OR nt=0) DESC, added DESC, priority DESC, id",
        2: "(goal>100) DESC, priority DESC, heat DESC, added DESC, id",
        3: "(priority=9) DESC, (goal>100) DESC, added, id",
        5: "(nf<goal OR nt<goal) DESC, added, id",
        6: f"({pending}) DESC, priority DESC, heat DESC, id",
    }
    order = orders.get(
        slot,
        """
        (priority=9 AND (nf=0 OR nt=0)) DESC, (priority=9) DESC, (goal>100) DESC,
        priority DESC, (nf+nt=0) DESC, heat DESC, added DESC, id""",
    )
    item = db.execute(
        f"""
        SELECT id FROM dramas WHERE (nf<goal OR nt<goal OR {pending}) {stocked}
        AND retry_at<=? AND description<>'' AND name<>'' ORDER BY {order} LIMIT 1
    """,
        (now,),
    ).fetchone()
    if item:
        return db.execute("SELECT * FROM dramas WHERE id=?", (item[0],)).fetchone()
    return None


def accept(db, row, fresh, now, error="no_valid_copy", delay=0, *, imported=False):
    """Merge partial batches against the current target inside a short transaction."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        active = db.execute("SELECT * FROM dramas WHERE id=?", (row["id"],)).fetchone()
        staged = staged_pools(db, active["id"])
        count, switched = 0, False
        for key in PLATFORMS:
            pool = json.loads(staged.get(key, active[key]))
            before = len(pool)
            seen = {(norm(e["title"]), norm(e["body"])) for e in pool}
            for item in fresh.get(key, []):
                if len(pool) >= active["goal"]:
                    break
                title, body = item["title"].strip(), item["body"].strip()
                fp = (norm(title), norm(body))
                if fp in seen or not all(fp):
                    continue
                seen.add(fp)
                pair = {"title": title, "body": body}
                if item.get("edition") == 2:
                    pair["edition"] = 2
                pool.append(pair)
                count += 1
            if key in staged:
                # A reporting correction may lower the visible target mid-batch.
                # Never replace a side with fewer pairs than it can serve today.
                old_size = active["nf" if key == "fb" else "nt"]
                ready = len(pool) >= min(old_size, active["goal"])
                if ready or len(pool) > before:
                    db.execute(
                        "UPDATE copy_rotation SET staged=? WHERE drama=? AND platform=?",
                        (None if ready else encode(pool), active["id"], key),
                    )
                if not ready:
                    continue
                switched = True
            elif len(pool) == before:
                continue
            _publish(db, active["id"], key, encode(pool), len(pool))
        if count or switched:
            db.execute("UPDATE dramas SET failures=0,last_error=NULL,retry_at=0 WHERE id=?", (row["id"],))
        elif not imported:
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
