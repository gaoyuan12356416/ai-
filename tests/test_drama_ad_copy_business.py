import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.drama_ad_copy import api, sync
from features.drama_ad_copy import business_pool as bp
from features.drama_ad_copy import export_pool as ex
from features.drama_ad_copy import library as lib


class BusinessFeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "hk.sqlite3"
        self.hk = sync.local(self.file)
        self.addCleanup(self.hk.close)
        self.db = lib.connect(Path(tmp.name) / "cpu.sqlite3", init=True)
        self.addCleanup(self.db.close)
        bp.initialize(self.db)
        lib.upsert(
            self.db,
            [{"drama_id": "Ab", "name": "An old friend", "language": "en", "description": "A story."}],
            100,
        )
        row = self.db.execute("SELECT * FROM dramas").fetchone()
        lib.accept(self.db, row, {"fb": [{"title": "The day", "body": "A great morning."}]}, 100)
        self.row = self.db.execute("SELECT * FROM dramas").fetchone()
        with self.db:
            self.db.execute("INSERT INTO copy_feed(cid) VALUES('Ab')")
            lib.put_mark(self.db, "copy_poll", 100)
            self.db.execute(
                "INSERT INTO copy_exports(drama,sent) VALUES(?,?)", (self.row["id"], self.row["rev"])
            )
        self.manual = ["Ab", "fb", "studio", "Tomorrow", "Who has the key?", None, None, 33]
        self.original = ["Ab", "fb", "ai", "The day", "A great morning.", "1479-Ab-en-fb-1", 1, 4]

    def get(self, p="fb"):
        sync.pull(self.hk, lambda req: sync.exchange(self.db, req))
        q = {"product_id": 1479, "items": [{"content_id": "Ab"}], "platform": p}
        return api.select(lib.encode(q).encode(), self.file)[1]["results"][0]

    def update(self, *items):
        bp.materialize(self.db, {"Ab"}, list(items), 110)

    def test_switch_disable_reactivate_and_rollback_keep_cursor(self):
        self.assertEqual(self.get()["copy_id"], "1479-Ab-en-fb-1")
        self.update(self.manual)
        self.assertEqual(self.get()["copy_source"], "ai")
        bp.switch(self.db, True)
        self.assertEqual(self.get()["copy_source"], "studio")
        self.assertEqual(self.get()["copy_id"], "1479-Ab-en-fb-db-33")
        self.assertEqual(self.get("tt")["source"], "template")
        self.update()
        self.assertEqual(self.get()["source"], "template")
        self.update(self.original)
        self.assertEqual(self.get()["copy_id"], "1479-Ab-en-fb-1")
        self.update(self.manual)
        self.assertEqual(ex.remaining(self.db), 0)
        bp.switch(self.db, False)
        self.assertEqual(self.get()["copy_source"], "ai")
        self.assertEqual(ex.remaining(self.db), 0)

    def test_new_generation_not_published_before_database_readback(self):
        self.update(self.original)
        bp.switch(self.db, True)
        lib.accept(self.db, self.row, {"tt": [{"title": "A clue", "body": "Someone left."}]}, 122)
        self.update(self.manual)
        self.assertEqual(self.get("tt")["source"], "template")
        self.assertEqual(ex.remaining(self.db), 1)
        self.update(self.manual, ["Ab", "tt", "studio", "One day", "Watch her face.", None, None, 34])
        self.assertEqual(self.get("tt")["body"], "Watch her face.")
        self.assertEqual(ex.remaining(self.db), 1)

    def test_bad_external_rows_duplicates_and_cap(self):
        rows = [
            self.manual,
            self.manual,
            self.original,
            ["ab", "fb", "wrong_case", "Other", "Other.", None, None, 9],
            ["Ab", "tt", "out", " ", "Bad.", None, None, 10],
        ]
        fb, tt, skip = bp.assemble("Ab", "en", rows)
        self.assertEqual(skip, 3)
        self.assertEqual(len(json.loads(fb)), 2)
        self.assertEqual(tt, "[]")
        rows = [["Ab", "fb", "ai", f"Title {i}", "One night.", str(i), i, i] for i in range(1, 501)]
        fb, _, skip = bp.assemble("Ab", "en", [*rows, self.manual])
        self.assertEqual(skip, 1)
        self.assertEqual(len(json.loads(fb)), 500)
        self.assertEqual(json.loads(fb)[0]["source"], "studio")

    def test_unknown_content_uses_catalog_and_never_other_language(self):
        with self.db:
            self.db.execute("INSERT INTO copy_feed(cid) VALUES('ab')")
        bp.materialize(self.db, {"ab"}, [["ab", *self.manual[1:]]], 123)
        self.assertEqual(self.db.execute("SELECT drama_id FROM wants").fetchone()[0], "ab")
        self.assertEqual(self.db.execute("SELECT dirty FROM copy_feed WHERE cid='ab'").fetchone()[0], 1)

    @patch.object(bp.catalog, "_query")
    def test_delayed_import_in_walk_and_no_incomplete_activation(self, read):
        read.return_value = [[302], ["walk", 2, "Late"]]
        self.assertEqual(bp.discover(self.db), 0)
        self.assertEqual(self.db.execute("SELECT dirty FROM copy_feed WHERE cid='Late'").fetchone()[0], 1)
        with self.assertRaises(RuntimeError):
            bp.switch(self.db, True)
        self.assertFalse(lib.mark(self.db, "copy_live"))

    def test_switch_during_exchange_uses_original_snapshot(self):
        self.update(self.manual)
        extra = lib.connect(Path(self.file).parent / "cpu.sqlite3")
        self.addCleanup(extra.close)
        before = self.db.execute("select rev from dramas").fetchone()[0]

        def flip(db, name):
            old = lib.mark(db, name)
            bp.switch(extra, True)
            return old

        with patch.object(sync, "mark", side_effect=flip):
            self.assertEqual(sync.exchange(self.db, {"after": before, "needs": []}), [])
        self.assertEqual(self.get()["copy_source"], "studio")

    @patch.object(bp.catalog, "_query")
    def test_incremental_reader_same_timestamp_and_failure(self, read):
        read.side_effect = [
            [[201], [1, "Ab", 200000000], [2, "Cd", 200000000]],
            [[202], [3, "Ab", 200000000]],
        ]
        with patch.object(bp, "PAGE", 2):
            self.assertEqual(bp.discover(self.db), 3)
        self.assertIn("id>2", read.call_args.args[1])
        self.assertEqual(lib.mark(self.db, "copy_poll"), 201)
        read.side_effect = RuntimeError("unavailable")
        self.update(self.manual)
        bp.switch(self.db, True)
        with self.assertRaises(RuntimeError):
            bp.refresh(self.db)
        self.assertEqual(lib.mark(self.db, "copy_poll"), 201)
        self.assertEqual(self.get()["copy_source"], "studio")

    @patch.object(bp, "fetch")
    @patch.object(bp, "discover", return_value=1)
    def test_replica_update_and_audit(self, discover, fetch):
        fetch.return_value = [self.original]
        self.assertEqual(bp.refresh(self.db)["changed"], 1)
        self.assertEqual(bp.audit(self.db)["missing"], 0)
        self.assertEqual(bp.audit(self.db)["mismatched"], 0)
        self.update(self.manual)
        self.assertEqual(bp.audit(self.db)["missing"], 1)
