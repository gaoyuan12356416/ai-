import sqlite3
import unittest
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


if __name__ == "__main__":
    unittest.main()
