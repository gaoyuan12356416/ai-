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
    @patch.object(ex.copy_mysql, "publish", side_effect=[OSError("sensitive"), None])
    def test_unknown_commit_waits_for_read_receipt(self, publish, read):
        with self.assertLogs(ex.LOG, "WARNING") as logs:
            self.assertEqual(ex.push(self.db, approved=set()), 1)
        self.assertNotIn("sensitive", str(logs.output))
        self.assertEqual([call.args[2] for call in publish.call_args_list], ["fb", "tt"])
        self.assertEqual(ex.remaining(self.db), 1)
        self.db.execute("UPDATE copy_pending SET started=0")
        read.side_effect = OSError("sensitive")
        with self.assertLogs(ex.LOG, "WARNING"):
            self.assertEqual(ex.push(self.db, approved=set()), 0)
        read.side_effect = None
        read.return_value = []
        self.assertEqual(ex.push(self.db, approved=set()), 0)
        self.assertEqual(publish.call_count, 2)
        read.return_value = [[1, "1479-Ab-en-fb-1"]]
        self.assertEqual(ex.push(self.db, approved=set()), 0)
        self.assertEqual(publish.call_count, 2)
        self.assertEqual(ex.remaining(self.db), 0)

    @patch.object(ex.copy_mysql, "writer", MagicMock())
    @patch.object(ex.copy_mysql, "publish", side_effect=[ex.copy_mysql.RolledBack(), None, None])
    def test_acknowledged_rollback_retries_only_failed_platform(self, publish):
        with patch.object(ex.time, "time", return_value=100), self.assertLogs(ex.LOG, "WARNING"):
            self.assertEqual(ex.push(self.db, approved=set()), 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM copy_pending").fetchone()[0], 0)
            self.assertEqual(ex.push(self.db, approved=set()), 0)
        with patch.object(ex.time, "time", return_value=161):
            self.assertEqual(ex.push(self.db, approved=set()), 1)
        self.assertEqual([call.args[2] for call in publish.call_args_list], ["fb", "tt", "fb"])
        self.assertEqual(ex.remaining(self.db), 0)

    @patch.object(ex.catalog, "_query", return_value=[])
    def test_pending_cursor_reaches_later_receipts(self, read):
        lib.upsert(self.db, [{"drama_id": str(i), "language": "en"} for i in range(30)], 100)
        with self.db:
            self.db.execute("INSERT INTO copy_exports(drama) SELECT id FROM dramas")
            self.db.execute("""INSERT INTO copy_pending SELECT id,'fb','digest',
                 CASE WHEN id=31 THEN '[]' ELSE '[[1,"waiting"]]' END,0 FROM dramas ORDER BY id""")
        ex.reconcile(self.db)
        self.assertEqual(read.call_count, 30)
        ex.reconcile(self.db)
        self.assertEqual(
            self.db.execute("SELECT fb FROM copy_exports WHERE drama=31").fetchone()[0], "digest"
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM copy_pending").fetchone()[0], 30)

    @patch.object(ex.copy_mysql, "writer", MagicMock())
    @patch.object(ex.copy_mysql, "publish")
    def test_ambiguous_content_skipped_without_blocking_other_ids(self, publish):
        lib.upsert(self.db, [{"drama_id": "Ab", "language": "ko"}, {"drama_id": "ab", "language": "en"}], 100)
        row = self.db.execute("SELECT * FROM dramas WHERE drama_id='ab'").fetchone()
        lib.accept(self.db, row, {"fb": [{"title": "C", "body": "Three."}]}, 101)
        self.assertEqual(ex.push(self.db, limit=1, approved=set()), 1)
        self.assertEqual(publish.call_args.args[1], "ab")
