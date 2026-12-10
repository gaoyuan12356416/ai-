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
from .selection import choose

ROUTE = b"/api/integrations/v2/drama-tiktok-account-assignments"
ROOT = Path("/data/tt-assignment")


class Generation:
    def __init__(self, raw):
        data = json.loads(gzip.decompress(raw))
        if data.get("format") != 1 or not data.get("portrait"):
            raise ValueError("invalid_tt_catalog")
        self.version = hashlib.sha256(raw).hexdigest()
        self.channels = data["channels"]
        for ch in self.channels:
            if not (isinstance(ch["asset_id"],str) and ch["asset_id"].isascii() and ch["asset_id"].isdigit()
                    and ch["language"] and type(ch["cents"]) is int and isinstance(ch["branches"],dict)):
                raise ValueError("invalid_channel")
        self.warm = data["warm"]
        self.aliases, self.themes = data["aliases"], data["themes"]
        self.directions = {cid:(a,langs) for a,langs,ids in data["directions"] for cid in ids}
        self.audiences = {(c["language"],a) for c in self.channels for a in c["branches"]}
        self.cache, self.lock = OrderedDict(), threading.Lock()

    def resolve(self, ids, deadline):
        now = time.monotonic()
        with self.lock:
            found = {cid:self.warm[cid] for cid in set(ids) if cid in self.warm}
            for cid in set(ids)-found.keys():
                cached = self.cache.get(cid)
                if cached and cached[0] > now:
                    found[cid] = cached[1]
        missing = set(ids)-found.keys()
        if not missing:
            return found
        from features.hk_sql_budget import budget_connection
        with budget_connection(role="read",deadline=deadline) as conn, conn.cursor() as cursor:
            reader = Reads(cursor,deadline)
            rows = dramas_for_pools(reader,{0:1479},{0:missing})
            cold = {}
            wants = set()
            for cid in missing:
                lang = rows[0,cid].get("language","")
                aud, langs = self.directions.get(cid,("",()))
                aud = aud if lang in langs else ""
                cold[cid] = [lang,aud,[]]
                if lang and (lang,aud) in self.audiences:
                    wants.add(cid)
            wanted = sorted(wants)
            for offset in range(0,len(wanted),8):
                batch = wanted[offset:offset+8]
                resources = reader.many("SELECT DISTINCT content_id,language,series_code,labels FROM "+TABLE+
                    "ads_drama_resource FORCE INDEX(content_id) WHERE app_id=1479 AND content_id IN ({ids}) LIMIT 20001",
                    batch,timeout=4000)
                if len(resources) >= 20001:
                    raise RuntimeError("resource_limit")
                grouped = defaultdict(list)
                for row in resources:
                    grouped[str(row["content_id"])].append(row)
                for cid in batch:
                    cold[cid][2] = topics(grouped[cid],self.aliases,self.themes).get(cold[cid][0],[])
        with self.lock:
            for cid, fact in cold.items():
                self.cache[cid] = (now + (300 if fact[0] else 30), fact)
                self.cache.move_to_end(cid)
            while len(self.cache)>16384:
                self.cache.popitem(last=False)
        found.update(cold)
        return found


class Service:
    def __init__(self, root=ROOT, snapshot=None):
        self.path = Path(snapshot or ROOT / "accounts.json.gz")
        self.db = Path(root)/"receipts.sqlite3"
        self.db.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS receipts(task_id TEXT PRIMARY KEY, external_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL, created REAL NOT NULL, version TEXT NOT NULL, "
                       "results TEXT NOT NULL, stages TEXT NOT NULL, facts TEXT NOT NULL)")
        self.current, self.stamp = None, None
        self.pool = ThreadPoolExecutor(max_workers=4,thread_name_prefix="tt-assign")
        self.pending = 0
        self.stop = threading.Event()
        self.refresh()
        self.loader = threading.Thread(target=self.watch,daemon=True,name="tt-catalog")
        self.loader.start()

    def watch(self):
        while not self.stop.wait(3):
            self.refresh()

    def refresh(self):
        try:
            with self.path.open("rb") as file:
                stat = os.fstat(file.fileno())
                stamp = (stat.st_ino,stat.st_mtime_ns)
                if stamp == self.stamp:
                    return
                snapshot = Generation(file.read())
            self.current, self.stamp = snapshot,stamp
        except (ValueError,OSError,TypeError,KeyError,EOFError):
            logging.getLogger(__name__).warning("tt_catalog_refresh_unavailable")

    def execute(self, gen, external, ids, request_id, deadline):
        facts = gen.resolve(ids,deadline)
        results, stages = choose(ids,facts,gen.channels)
        if time.monotonic() >= deadline:
            raise TimeoutError("deadline")
        task = "tt_"+uuid.uuid4().hex
        with closing(sqlite3.connect(self.db,timeout=min(5,max(0.05,deadline-time.monotonic())))) as db, db:
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?,?,?)",
                       (task,external,request_id,time.time(),gen.version,json.dumps(results),
                        json.dumps(stages),json.dumps(facts)))
        return dict(task_id=task,results=results)

    async def submit(self, raw, request_id, deadline):
        try:
            external, ids = validate(json.loads(raw.decode("utf-8")))
        except (InvalidRequest,ValueError,UnicodeError,RecursionError):
            return 400, {"error":"invalid_request"}
        generation = self.current
        if generation is None or self.pending >= 1024:
            return 503, {"error":"tt_selection_unavailable"}
        self.pending += 1
        try:
            result = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(
                self.pool,self.execute,generation,external,ids,request_id,deadline),max(.001,deadline-time.monotonic()))
            return 200,result
        except Exception as exc:
            logging.getLogger(__name__).error("tt_selection_failed request=%s category=%s",request_id,type(exc).__name__)
            return 503,{"error":"tt_selection_unavailable"}
        finally:
            self.pending -= 1

    def close(self):
        self.stop.set()
        self.loader.join()
        self.pool.shutdown()
