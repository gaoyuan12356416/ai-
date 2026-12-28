import json
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

from ai_video_editing import catalog_imports, source_jobs, runtime
from clip_batches.processing import BatchOrder, Coordinator, editor_actor


class FifoTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.rt = rt = runtime.Runtime(root.name)
        catalog_imports.setup(rt)
        source_jobs.setup(rt)
        with rt.db(True) as db:
            db.executescript("""CREATE TABLE batches(id,actor,created,config);
                CREATE TABLE targets(id,batch,target,done,next_at,stage,progress);""")
            # Reverse insertion and child job creation order. Different owners
            # have the same catalog key and must not share work or leases.
            for i, name in enumerate(("late", "early", "closed")):
                actor = dict(tenant_key="t", user_id=name)
                who = runtime.owner(editor_actor(actor))
                db.execute("INSERT INTO batches VALUES(?,?,?,'{}')", (name, json.dumps(actor), 3-i))
                target = dict(catalog="dramawave", key="same", episodes=[1], count=1)
                stage = "等待剧集导入队列" if name == "early" else "导入剧集"
                db.execute("INSERT INTO targets VALUES(?,?,?,?,?,?,0)",
                           (name, name, json.dumps(target), int(name == "closed"), i, stage))
                db.execute("""INSERT INTO catalog_imports
                    (id,owner,product,source_key,episode,status,created,updated,asset_id)
                    VALUES (?,?,'dramawave','same',1,'ready',?,0,?)""", (name, who, i, name))
                db.execute("""INSERT INTO editor_source_jobs
                    (id,owner,fingerprint,asset_id,snapshot,status,created,updated)
                    VALUES (?,?,'key',?,'{}','queued',?,0)""", (name, who, name, i))
        rt.batch_order = BatchOrder(rt, rt)

    def test_oldest_eligible_target_even_when_waiting_for_import(self):
        c = Coordinator.__new__(Coordinator)
        c.lock, c.store, c.busy, c.advance = threading.Lock(), self.rt, set(), Mock()
        c.step()
        self.assertEqual(c.advance.call_args.args[0]["id"], "early")
        with self.rt.db(True) as db:
            db.execute("UPDATE targets SET next_at=? WHERE id='early'", (time.time()+90,))
        c.step()
        self.assertEqual(c.advance.call_args.args[0]["id"], "late")

    def test_episode_and_analysis_inherit_batch_order(self):
        job = source_jobs.claim(self.rt, batches=True)
        self.assertEqual(job["id"], "early")
        self.assertTrue(job["lease"].startswith("clip_"))
        self.assertEqual(source_jobs.claim(self.rt, batches=True)["id"], "late")
        with self.rt.db(True) as db:
            db.execute("UPDATE catalog_imports SET status='queued',asset_id='' WHERE id!='closed'")
        job = catalog_imports.claim(self.rt, batches=True)
        self.assertEqual(job["id"], "early")
        self.assertTrue(job["lease"].startswith("clip_"))
        self.assertEqual(catalog_imports.claim(self.rt, batches=True)["id"], "late")
        self.assertIsNone(catalog_imports.claim(self.rt, batches=True))
