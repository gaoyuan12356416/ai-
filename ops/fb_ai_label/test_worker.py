import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import worker


class LabelTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(worker.SCHEMA)
        self.db.execute("insert into labels(page,video,published,owner,preferred,historical) values('1234','5678',1,'','1',1)")
        self.directory = {"1234":[("1", "", "test")]}

    def process(self, results):
        with patch.object(worker, "graph_batch", side_effect=results) as api:
            worker.process(self.db, list(self.db.execute("select * from labels")), self.directory)
        return api, self.db.execute("select * from labels").fetchone()

    def test_page_scoped_update_with_exact_receipt(self):
        api, result = self.process([[(200, {"id":"5678","post_id":"9012"})], [(200,{"success":True})]])
        self.assertEqual(result["state"], "accepted")
        self.assertEqual(api.call_args.args[0], [("POST","1234_9012",{"is_ai_generated":"true"},"test")])

    def test_no_cross_page_or_cross_owner(self):
        api, result = self.process([[(200, {"id":"5678","post_id":"1235_9012"})]])
        self.assertEqual(api.call_count, 1)
        self.assertNotEqual(result["state"], "accepted")
        self.db.execute("update labels set owner='7'")
        api, result = self.process([])
        self.assertEqual(api.call_count, 0)
        self.assertEqual(result["state"], "unavailable")

    def test_failure_is_not_marked_accepted(self):
        _, row = self.process([[(200,{"id":"5678","post_id":"9012"})], [(400,{"error":{"code":200}})]])
        self.assertEqual(row["native"], "1234_9012")
        self.assertIsNone(row["receipt_at"])
        self.assertEqual(row["reason"], "update:200:")

    def test_verified_native_mapping_skips_video_lookup(self):
        with patch.object(worker, "known_posts", return_value={"1234_5678":"1234_9012"}):
            api, row = self.process([[(200, {"success":True})]])
        self.assertEqual(api.call_count, 1)
        self.assertEqual(row["native"], "1234_9012")

    def test_timeline_fallback_requires_exact_video_attachment(self):
        posts = [{"id":"1234_111","attachments":{"data":[{"media_type":"video","target":{"id":"7777"}}]}},
                 {"id":"1234_9012","attachments":{"data":[{"media_type":"video","target":{"id":"5678"}}]}}]
        _, row = self.process([[(400, {"error":{"code":100,"error_subcode":33}})],
                               [(200, {"data":posts})], [(200, {"success":True})]])
        self.assertEqual(row["native"], "1234_9012")
        self.assertEqual(row["state"], "accepted")

    def test_backfill_boundary_and_toggle_at_publish_time(self):
        cutoff = 1760000000
        self.db.execute("INSERT INTO config VALUES('history_end',?)", (cutoff,))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "source.sqlite3"
            src = sqlite3.connect(path)
            src.executescript("CREATE TABLE switches(id INTEGER PRIMARY KEY,endpoint,at,enabled);"
                              "CREATE TABLE events(page_id,video,published,owner,preferred);")
            src.executemany("INSERT INTO switches(endpoint,at,enabled) VALUES('fb_ai_label',?,?)",
                            [(cutoff-10,0),(cutoff+3,1)])
            offsets = [-86401,-86400,0,1,3]
            src.executemany("INSERT INTO events VALUES('9876',?,?,'','')",
                            [(str(i), worker.stamp(cutoff+s)) for i,s in enumerate(offsets)])
            src.commit()
            src.close()
            query = "SELECT * FROM events WHERE published BETWEEN ? AND ?"
            with patch.multiple(worker, SOURCE=path, SETTINGS=path, AUTO=query, MANUAL=query):
                worker.discover(self.db, cutoff+4)
                worker.discover(self.db, cutoff+5)
        rows = list(self.db.execute("SELECT video,historical,state FROM labels WHERE page='9876' ORDER BY video"))
        self.assertEqual([tuple(r) for r in rows], [('1',1,'pending'),('2',1,'pending'),
                                                     ('3',0,'off'),('4',0,'pending')])


if __name__ == "__main__":
    unittest.main()
