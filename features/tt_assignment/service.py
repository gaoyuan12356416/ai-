"""Frozen channel portraits, bounded indexed cold reads, and a durable per-call receipt."""

from __future__ import annotations
import asyncio
from collections import defaultdict, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from features.fb_page_assignment.service import InvalidRequest, validate
from features.fb_page_assignment_v2.catalog import Reads, dramas_for_pools, TABLE
from features.fb_page_assignment_v2.snapshot import topics
from functools import partial
from .selection import Usage, choose

ROUTE = b"/api/integrations/v2/drama-tiktok-account-assignments"
ROOT = Path("/data/tt-assignment")


class BindingChanged(Exception):
    pass


class Generation:
    def __init__(self, raw):
        data = json.loads(gzip.decompress(raw))
        if data.get("format") != 1 or not data.get("portrait"):
            raise ValueError("invalid_tt_catalog")
        self.version = hashlib.sha256(raw).hexdigest()
        self.channels = []
        for ch in data["channels"]:
            bc = ch.get("bc_id")
            if not (isinstance(bc, str) and bc.isascii() and bc.isdigit()):
                continue
            if not (
                isinstance(ch["asset_id"], str)
                and ch["asset_id"].isascii()
                and ch["asset_id"].isdigit()
                and ch["language"]
                and type(ch["cents"]) is int
                and isinstance(ch["branches"], dict)
            ):
                raise ValueError("invalid_channel")
            self.channels.append(ch)
        if data["channels"] and not self.channels:
            raise ValueError("missing_bc_bindings")
        skipped = len(data["channels"]) - len(self.channels)
        if skipped:
            logging.getLogger(__name__).warning("tt_invalid_bc_skipped count=%d", skipped)
        self.warm = data["warm"]
        self.aliases, self.themes = data["aliases"], data["themes"]
        self.directions = {cid: (a, langs) for a, langs, ids in data["directions"] for cid in ids}
        self.audiences = {
            (c["language"], a) for c in self.channels for a in set(c["branches"]) | set(c.get("paid", {}))
        }
        if len({ch["asset_id"] for ch in self.channels}) != len(self.channels):
            raise ValueError("duplicate_asset")
        self.cache, self.lock = OrderedDict(), threading.Lock()

    def resolve(self, ids, deadline):
        now = time.monotonic()
        with self.lock:
            found = {cid: self.warm[cid] for cid in set(ids) if cid in self.warm}
            for cid in set(ids) - found.keys():
                cached = self.cache.get(cid)
                if cached and cached[0] > now:
                    found[cid] = cached[1]
        missing = set(ids) - found.keys()
        if not missing:
            return found
        from features.hk_sql_budget import budget_connection

        with budget_connection(role="read", deadline=deadline) as conn, conn.cursor() as cursor:
            reader = Reads(cursor, deadline)
            rows = dramas_for_pools(reader, {0: 1479}, {0: missing})
            cold = {}
            wants = set()
            for cid in missing:
                lang = rows[0, cid].get("language", "")
                aud, langs = self.directions.get(cid, ("", ()))
                aud = aud if lang in langs else ""
                cold[cid] = [lang, aud, []]
                if lang and (lang, aud) in self.audiences:
                    wants.add(cid)
            wanted = sorted(wants)
            for offset in range(0, len(wanted), 8):
                batch = wanted[offset : offset + 8]
                resources = reader.many(
                    "SELECT DISTINCT content_id,language,series_code,labels FROM "
                    + TABLE
                    + "ads_drama_resource FORCE INDEX(content_id) WHERE app_id=1479 AND content_id IN ({ids}) LIMIT 20001",
                    batch,
                    timeout=4000,
                )
                if len(resources) >= 20001:
                    raise RuntimeError("resource_limit")
                grouped = defaultdict(list)
                for row in resources:
                    grouped[str(row["content_id"])].append(row)
                for cid in batch:
                    cold[cid][2] = topics(grouped[cid], self.aliases, self.themes).get(cold[cid][0], [])
        with self.lock:
            for cid, fact in cold.items():
                self.cache[cid] = (now + (300 if fact[0] else 30), fact)
                self.cache.move_to_end(cid)
            while len(self.cache) > 16384:
                self.cache.popitem(last=False)
        found.update(cold)
        return found


class Service:
    def __init__(self, root=ROOT, snapshot=None):
        self.path = Path(snapshot or ROOT / "accounts.json.gz")
        self.db = Path(root) / "receipts.sqlite3"
        self.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipts(task_id TEXT PRIMARY KEY, external_id TEXT NOT NULL,"
                "request_id TEXT NOT NULL, created REAL NOT NULL, version TEXT NOT NULL, "
                "results TEXT NOT NULL, stages TEXT NOT NULL, facts TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS tt_distribution(day INTEGER,lang TEXT,asset TEXT,n INTEGER,"
                "focus TEXT,PRIMARY KEY(day,lang,asset))"
            )
            db.execute("CREATE TABLE IF NOT EXISTS tt_replay(digest TEXT PRIMARY KEY,task TEXT,expires REAL)")
            db.execute("CREATE INDEX IF NOT EXISTS tt_replay_expires ON tt_replay(expires)")
            db.execute("DELETE FROM tt_replay WHERE expires<=?", (time.time(),))
            db.execute("DELETE FROM tt_distribution WHERE day<?", (int((time.time() + 28800) // 86400) - 7,))
            db.commit()
        self.current, self.stamp = None, None
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tt-assign")
        self.pending = 0
        self.stop = threading.Event()
        self.refresh()
        self.loader = threading.Thread(target=self.watch, daemon=True, name="tt-catalog")
        self.loader.start()

    def watch(self):
        while not self.stop.wait(3):
            self.refresh()

    def refresh(self):
        try:
            with self.path.open("rb") as file:
                stat = os.fstat(file.fileno())
                stamp = (stat.st_ino, stat.st_mtime_ns)
                if stamp == self.stamp:
                    return
                snapshot = Generation(file.read())
            self.current, self.stamp = snapshot, stamp
            print(
                "tt_snapshot_loaded",
                snapshot.version,
                "channels",
                len(snapshot.channels),
                "paid",
                sum(bool(c.get("paid")) for c in snapshot.channels),
                flush=True,
            )
        except (ValueError, OSError, TypeError, KeyError, EOFError):
            logging.getLogger(__name__).warning("tt_catalog_refresh_unavailable")

    def execute(self, gen, external, ids, request_id, deadline, *, single_asset=False, reuse_result=False):
        # Resolve cold reads outside the write transaction. Counters, optional replay
        # keys and the actual receipt are committed together, including under timeout.
        key = (
            hashlib.sha256(json.dumps([external, ids, single_asset]).encode()).hexdigest()
            if reuse_result
            else None
        )
        with closing(sqlite3.connect(self.db, timeout=min(5, max(0.05, deadline - time.monotonic())))) as db:
            if key:
                hit = self.replay(db, key, gen)
                if hit:
                    return hit
            facts = gen.resolve(ids, deadline)
            if time.monotonic() >= deadline:
                raise TimeoutError("deadline")
            db.execute("BEGIN IMMEDIATE")
            if key:
                hit = self.replay(db, key, gen)
                if hit:
                    return hit
            now = time.time()
            day = int((now + 8 * 3600) // 86400)
            usage = Usage()
            for lang, asset, count, focus in db.execute(
                "SELECT lang,asset,n,focus FROM tt_distribution WHERE day=?", (day,)
            ):
                if not asset:
                    usage.turns[lang] = count
                else:
                    usage.loads[lang, asset] = count
                    if focus:
                        usage.focus[lang, asset] = focus
            before = usage.turns.copy()
            results, stages = choose(ids, facts, gen.channels, usage, single_asset=single_asset)
            changed = {(facts[r["drama_id"]][0], r["asset_id"]) for r in results if r["asset_id"]}
            updates = [(day, l, a, usage.loads[l, a], usage.focus.get((l, a), "")) for l, a in changed]
            updates.extend((day, l, "", n, "") for l, n in usage.turns.items() if n != before[l])
            db.executemany("INSERT OR REPLACE INTO tt_distribution VALUES(?,?,?,?,?)", updates)
            task = "tt_" + uuid.uuid4().hex
            db.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?,?,?,?)",
                (
                    task,
                    external,
                    request_id,
                    now,
                    gen.version,
                    json.dumps(results),
                    json.dumps(stages),
                    json.dumps(facts),
                ),
            )
            if key:
                db.execute("DELETE FROM tt_replay WHERE expires<=?", (now,))
                db.execute("INSERT OR REPLACE INTO tt_replay VALUES(?,?,?)", (key, task, now + 86400))
            if time.monotonic() >= deadline:
                raise TimeoutError("deadline")
            db.commit()
        return dict(task_id=task, results=results), stages, facts

    @staticmethod
    def replay(db, key, gen):
        row = db.execute(
            "SELECT r.task_id,r.results,r.stages,r.facts FROM tt_replay k "
            "JOIN receipts r ON r.task_id=k.task WHERE k.digest=? AND k.expires>?",
            (key, time.time()),
        ).fetchone()
        if not row:
            return None
        results, stages, facts = map(json.loads, row[1:])
        active = {c["asset_id"]: c for c in gen.channels}
        for result in results:
            if result["asset_id"] is None:
                result["bc_id"] = None
                continue
            channel = active.get(result["asset_id"])
            if not channel or channel["language"] != facts[result["drama_id"]][0]:
                raise BindingChanged()
            # Pre-upgrade receipts lack bc_id. Enrich the response only, never reassign a stored pair.
            if result.setdefault("bc_id", channel["bc_id"]) != channel["bc_id"]:
                raise BindingChanged()
        return dict(task_id=row[0], results=results), stages, facts

    async def submit(self, raw, request_id, deadline):
        try:
            payload = json.loads(raw.decode("utf-8"))
            external, ids = validate(payload)
            if any(
                type(payload.get(k, False)) is not bool
                for k in ("single_asset", "reuse_result", "include_details")
            ):
                raise ValueError("invalid_option")
        except (InvalidRequest, ValueError, UnicodeError, RecursionError):
            return 400, {"error": "invalid_request"}
        generation = self.current
        if generation is None or self.pending >= 1024:
            return 503, {"error": "tt_selection_unavailable"}
        self.pending += 1
        try:
            job = partial(
                self.execute,
                generation,
                external,
                ids,
                request_id,
                deadline,
                single_asset=payload.get("single_asset", False),
                reuse_result=payload.get("reuse_result", False),
            )
            result, stages, facts = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(self.pool, job),
                max(0.001, deadline - time.monotonic()),
            )
            if payload.get("include_details"):
                for row, stage in zip(result["results"], stages):
                    lang = facts[row["drama_id"]][0] or None
                    row.update(
                        stage="unknown_language" if stage == "no_language" and not lang else stage,
                        language=lang,
                    )
            return 200, result
        except BindingChanged:
            return 409, {"error": "assignment_no_longer_available"}
        except Exception as exc:
            logging.getLogger(__name__).error(
                "tt_selection_failed request=%s category=%s", request_id, type(exc).__name__
            )
            return 503, {"error": "tt_selection_unavailable"}
        finally:
            self.pending -= 1

    def close(self):
        self.stop.set()
        self.loader.join()
        self.pool.shutdown()
