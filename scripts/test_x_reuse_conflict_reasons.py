from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.x_material_effects import reuse


class ConflictReasonsTest(unittest.TestCase):
    def test_check_reports_receipts_active_and_history_without_changing_blocked_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "post.sqlite3"
            with closing(sqlite3.connect(ledger)) as db:
                db.executescript("""
                    CREATE TABLE x_post_queue(id, material_key, account_id, status, updated_at, manual_run_id, pool_item_id);
                    CREATE TABLE x_post_publish_log(queue_id, unknown_outcome, status, x_post_id, published_at);
                    CREATE TABLE x_post_repost_ledger(queue_id, unknown_outcome, status, repost_id, reposted_at);
                    CREATE TABLE x_post_manual_run(id, external_task_key, reuse_context_json, account_ids_json);
                    CREATE TABLE x_post_material_pool(id, material_key);
                    CREATE TABLE x_post_manual_material_reservation(material_key,manual_run_id,state);
                    INSERT INTO x_post_queue VALUES(1,'12','B','unknown','',NULL,NULL),(2,'13','B','queued','',NULL,NULL),
                        (3,'14','A','published','',NULL,NULL),(4,'16','B','published','',NULL,NULL);
                    INSERT INTO x_post_publish_log VALUES(1,1,'post_creating','',''),(3,0,'published','post',datetime('now'));
                    INSERT INTO x_post_material_pool VALUES(5,'15');
                    CREATE TABLE x_auto_task(id,account_id,material_id,status,unknown_outcome,published_at_utc,finished_at_utc,updated_at);
                    INSERT INTO x_auto_task VALUES(10,'B','11','retry_wait',1,'','',''),(11,'B','12','reserved',0,'','',''),
                        (12,'B','17','reserved',0,'','','');
                """)
            query = dict(action="check", account_id="A", material_window_days=3,
                         material_ids=[str(i) for i in range(10, 19)])
            with patch.object(reuse, "LEDGERS", [ledger]), patch.object(reuse, "AUTO_PATHS", {"tag":ledger}):
                plain = reuse.handle(query)
                explained = reuse.handle(dict(query, explain=True))
            self.assertEqual(plain, dict(ok=True, blocked=explained["blocked"]))
            self.assertEqual(explained["reasons"], {"11":"receipt", "12":"receipt", "13":"active",
                                                     "14":"history", "15":"manual_pool", "17":"active"})
            self.assertEqual(sorted(explained["reasons"]), plain["blocked"])


if __name__ == "__main__":
    unittest.main()
