import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from features.pipeline_dispatch.adapters import AdapterRegistry
from features.pipeline_dispatch.core import DispatchError, DispatchStore
from features.pipeline_dispatch.service import Coordinator


class CoverAdmission(unittest.TestCase):
    def test_commit_to_shared_queue_without_collection(self):
        with tempfile.TemporaryDirectory() as temp:
            native = Path(temp) / "native.sqlite"
            store = DispatchStore(Path(temp) / "shared.sqlite")
            registry = AdapterRegistry.from_paths({"youtube": str(native)}, {("youtube", "preparation"): object()})
            coordinator = Coordinator(store, registry, internal_token="i"*32, master_key="m"*32)
            task = "a"*32
            with contextlib.closing(sqlite3.connect(native)) as conn:
                conn.execute("CREATE TABLE youtube_auto_preparation(id TEXT PRIMARY KEY,tenant TEXT,owner TEXT,state TEXT,version INTEGER,body TEXT,created_at TEXT,updated_at TEXT)")
                store.channel_enabled("youtube", True)
                now = store.now()
                body = {"current_version":1, "channel":{"channel_id":"channel-A"}}
                conn.execute("INSERT INTO youtube_auto_preparation VALUES(?,?,?,?,?,?,?,?)",
                             (task,"tenant","owner","queued_generation",1,json.dumps(body),now,now))
                conn.commit()
                route = "/internal/pipeline/admin/offer-youtube-cover"
                with self.assertRaises(DispatchError):
                    coordinator.route(route, {"task_id":task}, {"node_id":"cpu-main"})
                for _ in range(2):
                    self.assertTrue(coordinator.route(route, {"task_id":task}, {"internal":True})["offered"])
                with contextlib.closing(store.connect()) as shared:
                    rows = shared.execute("SELECT source_key,stage,status,hold_reason FROM pipeline_job").fetchall()
                    self.assertEqual([tuple(row) for row in rows], [("youtube:preparation:"+task,"prepare","queued","")])
                conn.execute("UPDATE youtube_auto_preparation SET state='review'")
                conn.commit()
                self.assertFalse(coordinator.offer_youtube_cover(task)["offered"])
