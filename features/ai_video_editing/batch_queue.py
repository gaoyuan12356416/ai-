"""Keep editor slots shared. Reorder only an already eligible batch turn."""
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import sqlite3

LOG = logging.getLogger(__name__)
PREFIX = '["clip-batches:'


def _rank(ledger, db, table):
    ranks = {}
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=.05)) as b:
        if table == "tasks":
            rows = b.execute("""SELECT b.actor,o.id FROM batches b JOIN targets t ON t.batch=b.id
                JOIN outputs o ON o.target=t.id WHERE t.done=0 ORDER BY b.created,b.rowid,o.rowid""")
        else:
            rows = b.execute("""SELECT b.actor,t.target FROM batches b JOIN targets t ON t.batch=b.id
                WHERE t.done=0 ORDER BY b.created,b.rowid,t.rowid""")
        for n, (actor, value) in enumerate(rows):
            actor = json.loads(actor)
            who = json.dumps(["clip-batches:" + str(actor["tenant_key"]), str(actor["user_id"])],
                             separators=(",", ":"))
            if table == "tasks":
                ranks.setdefault((who, value), n)
                continue
            target = json.loads(value)
            if not target["count"]:
                continue
            key = (who, target["catalog"], target["key"])
            if table == "catalog_imports":
                for ep in target["episodes"]:
                    ranks.setdefault((*key, ep), n)
            else:
                episodes = set(target["episodes"])
                for ep, aid in db.execute("""SELECT episode,asset_id FROM catalog_imports
                        WHERE owner=? AND product=? AND source_key=? AND asset_id!=''""", key):
                    if ep in episodes:
                        ranks.setdefault((who, aid), n)
    return ranks


def first(rt, db, table, eligible, now, order):
    # All SQL fragments are internal constants from the three claim functions.
    head = db.execute(f"SELECT * FROM {table} WHERE {eligible} ORDER BY {order} LIMIT 1",
                      (now,)).fetchone()
    if head is None or not head["owner"].startswith(PREFIX):
        return head
    root = Path(os.environ.get("CLIP_BATCH_ROOT") or rt.root.parent / "clip-batches/state")
    ledger = root / "batches.sqlite3"
    try:
        if not ledger.is_file():
            return head
        ranks = _rank(ledger, db, table)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        LOG.warning("Clip order unavailable, using normal queue (%s)", type(exc).__name__)
        return head
    if not ranks:
        return head
    fields = {"tasks": "owner,id", "catalog_imports": "owner,product,source_key,episode",
              "editor_source_jobs": "owner,asset_id"}[table]
    db.create_function("parent_order", -1, lambda *key: ranks.get(key, 2**31))
    return db.execute(f"""SELECT * FROM {table} WHERE ({eligible}) AND owner LIKE ?
                       ORDER BY parent_order({fields}),{order} LIMIT 1""",
                      (now, PREFIX + "%")).fetchone()
