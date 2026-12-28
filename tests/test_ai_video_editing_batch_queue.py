import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from features.ai_video_editing import catalog_imports, runtime, source_jobs


class SharedSlots(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.rt = rt = runtime.Runtime(root / "editor")
        catalog_imports.setup(rt)
        source_jobs.setup(rt)
        self.ledger = root / "clip-batches/state/batches.sqlite3"
        self.ledger.parent.mkdir(parents=True)
        b = sqlite3.connect(self.ledger)
        self.addCleanup(b.close)
        with b, rt.db(True) as db:
            b.executescript("""CREATE TABLE batches(id,actor,created);
                CREATE TABLE targets(id,batch,target,done);
                CREATE TABLE outputs(id,target);""")
            for i, name in enumerate(("late", "early")):
                actor = dict(tenant_key="t", user_id=name)
                who = runtime.owner(dict(tenant_key="clip-batches:t", user_id=name))
                b.execute("INSERT INTO batches VALUES(?,?,?)", (name, json.dumps(actor), 2-i))
                target = dict(catalog="dramawave", key="key", count=1, episodes=[1,2])
                b.execute("INSERT INTO targets VALUES(?,?,?,0)", (name, name, json.dumps(target)))
                b.execute("INSERT INTO outputs VALUES(?,?)", (name, name))
                db.execute("""INSERT INTO tasks(id,owner,project,version,unit_id,unit_data,status,created)
                    VALUES (?,?,?,1,'u','{}','queued',?)""", (name, who, name, i))
                db.execute("""INSERT INTO catalog_imports(id,owner,product,source_key,episode,status,
                    created,updated,asset_id) VALUES (?,?,'dramawave','key',1,'ready',?,0,?)""",
                    ("asset-"+name, who, i, name))
                db.execute("""INSERT INTO catalog_imports(id,owner,product,source_key,episode,status,
                    created,updated) VALUES (?,?,'dramawave','key',2,'queued',?,0)""", (name, who, i))
                db.execute("""INSERT INTO editor_source_jobs(id,owner,fingerprint,asset_id,snapshot,
                    status,created,updated) VALUES (?,?,'key',?,'{}','queued',?,0)""", (name, who, name, i))
        b.close()

    def test_parent_order_and_live_leases(self):
        for claim in (catalog_imports.claim, source_jobs.claim, runtime.Runtime.claim):
            self.assertEqual("early", claim(self.rt)["id"])
            self.assertEqual("late", claim(self.rt)["id"])
            self.assertIsNone(claim(self.rt))

    def test_ordinary_turn_preserved(self):
        with self.rt.db(True) as db:
            db.execute("UPDATE tasks SET owner='interactive' WHERE id='late'")
        self.assertEqual("late", self.rt.claim()["id"])

    def test_no_batch_ledger(self):
        self.ledger.unlink()
        self.assertEqual("late", self.rt.claim()["id"])
        self.assertFalse(self.ledger.exists())
