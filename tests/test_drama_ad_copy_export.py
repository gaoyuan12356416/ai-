import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from features.drama_ad_copy import export_pool as ex
from features.drama_ad_copy import library as lib


class ExportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = lib.connect(Path(folder.name) / "test", init=True)
        self.addCleanup(self.db.close)
        ex.initialize(self.db)
        lib.upsert(
            self.db, [{"drama_id": "Ab", "language": "en", "name": "Film", "description": "Plot"}], 100
        )
        row = self.db.execute("select * from dramas").fetchone()
        lib.accept(
            self.db,
            row,
            {"fb": [{"title": "A", "body": "One."}], "tt": [{"title": "B", "body": "Two.", "edition": 2}]},
            100,
        )

    @patch.object(ex.copy_mysql, "writer", MagicMock())
    @patch.object(ex.copy_mysql, "publish")
    def test_compatibility_and_changed_side_only(self, publish):
        approved = {("Ab", "tt", "B", "Two.")}
        self.assertEqual(ex.push(self.db, approved=approved), 2)
        fb, tt = [call.args[3][0] for call in publish.call_args_list]
        self.assertEqual(fb["copy_id"], "1479-Ab-en-fb-1")
        self.assertEqual(tt["copy_id"], "1479-Ab-en-tt-" + ex.suffix("B", "Two."))
        self.assertEqual((fb["source"], tt["source"]), ("ai", "ai_reviewed"))
        self.assertEqual(ex.push(self.db, approved=approved), 0)
        row = self.db.execute("select * from dramas").fetchone()
        lib.accept(self.db, row, {"fb": [{"title": "C", "body": "Three."}]}, 101)
        self.assertEqual(ex.push(self.db, approved=approved), 2)
        self.assertEqual(publish.call_count, 3)
        self.assertEqual(ex.remaining(self.db), 0)

    @patch.object(ex.copy_mysql, "writer", MagicMock())
    @patch.object(ex.catalog, "_query")
    @patch.object(ex.copy_mysql, "publish", side_effect=OSError)
    def test_unknown_commit_waits_for_read_receipt(self, publish, read):
        with self.assertRaises(OSError):
            ex.push(self.db, approved=set())
        read.return_value = []
        self.assertEqual(ex.push(self.db, approved=set()), 0)
        self.assertEqual(publish.call_count, 1)
        read.return_value = [[1, "1479-Ab-en-fb-1"]]
        publish.side_effect = None
        self.assertEqual(ex.push(self.db, approved=set()), 1)
        self.assertEqual(publish.call_args.args[2], "tt")
        self.assertEqual(ex.remaining(self.db), 0)
