"""Offline tests of the writer boundary and the exact pool reconciliation expressions."""

import re
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from features.drama_ad_copy import copy_mysql as m


def pairs(n):
    return [
        dict(copy_id=f"copy-{i}", source="ai", title=f"제목 {i}", body="She heard his thoughts.")
        for i in range(n)
    ]


class WriterTests(unittest.TestCase):
    def test_writer_uses_fixed_primary_and_closes_on_mismatch(self):
        driver = MagicMock()
        conn = driver.connect.return_value
        cur = conn.cursor.return_value.__enter__.return_value
        with patch.dict("sys.modules", pymysql=driver), patch.object(m, "ENV") as env:
            env.read_text.return_value = (
                "ADMIN_MAPPING_MYSQL_HOST=irrelevant\nADMIN_MAPPING_MYSQL_PORT=63350\n"
                "ADMIN_MAPPING_MYSQL_USER=test\nADMIN_MAPPING_MYSQL_PASSWORD=fake\n"
            )
            cur.fetchone.return_value = ("ads_ai", 0)
            with m.writer() as actual:
                self.assertIs(actual, conn)
            cfg = driver.connect.call_args.kwargs
            self.assertEqual((cfg["host"], cfg["port"], cfg["database"]), ("101.32.56.53", 63353, "ads_ai"))
            self.assertFalse(cfg["autocommit"])
            cur.execute.assert_called_once_with("SELECT DATABASE(),@@read_only")
            for wrong in (("ads_ai", 1), ("kunlunads_dev", 0)):
                cur.fetchone.return_value = wrong
                with self.assertRaisesRegex(RuntimeError, "endpoint_mismatch"), m.writer():
                    self.fail("yielded a connection before verifying the endpoint")
            self.assertEqual(conn.close.call_count, 3)

    def test_create_only_accepts_one_target_statement(self):
        sql = m.SCHEMA.read_text(encoding="utf-8").strip()
        with patch.object(m, "writer") as writer:
            m.create_table()
            cursor = writer.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.execute.assert_called_once_with(sql)
            self.assertIn(
                "UNIQUE KEY `uq_copy_slot` (`product_id`, `content_id`, `platform`, `slot_no`)", sql
            )
            self.assertIn("KEY `idx_copy_updated` (`product_id`, `updated_at`, `id`)", sql)
            with patch.object(m, "SCHEMA") as schema:
                for bad in (
                    sql.replace("ads_ai", "kunlunads_dev"),
                    sql[:-1] + " COMMENT='extra';",
                    sql + " SELECT 1;",
                    sql.replace("BIGINT", "INT;"),
                ):
                    schema.read_text.return_value = bad
                    with self.assertRaises(ValueError):
                        m.create_table()
            writer.assert_called_once()

    def test_batches_share_one_transaction_and_propagate_failures(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        m.publish(conn, "Ab", "tt", pairs(500))
        self.assertEqual([len(c.args[1]) for c in cur.executemany.call_args_list], [100] * 5)
        self.assertEqual(cur.executemany.call_args.args[1][-1][:4], (1479, "Ab", "tt", 500))
        conn.begin.assert_called_once()
        conn.commit.assert_called_once()
        conn.reset_mock()
        cur.executemany.side_effect = [None, OSError("failed batch")]
        with self.assertRaises(m.RolledBack) as caught:
            m.publish(conn, "Ab", "tt", pairs(101))
        self.assertIsInstance(caught.exception.__cause__, OSError)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
        cur.execute.assert_not_called()
        conn.reset_mock()
        conn.rollback.side_effect = OSError("disconnected")
        cur.executemany.side_effect = OSError("failed before commit")
        with self.assertRaisesRegex(OSError, "failed before commit"):
            m.publish(conn, "Ab", "tt", pairs(1))
        conn.rollback.assert_called_once()
        conn.reset_mock()
        conn.commit.side_effect = OSError("unknown commit")
        with self.assertRaisesRegex(OSError, "unknown commit"):
            m.publish(conn, "Ab", "tt", [])
        conn.rollback.assert_not_called()

    def test_invalid_scope_or_pair_never_retires_the_pool(self):
        conn = MagicMock()
        for args in [
            ("Ab", "fb", pairs(501)),
            ("", "tt", []),
            ("Ab", "other", []),
            ("Ab", "tt", None),
            ("Ab", "fb", [dict(pairs(1)[0], copy_id="")]),
        ]:
            with self.assertRaises(ValueError):
                m.publish(conn, *args)
        conn.begin.assert_not_called()

    def test_replay_shrink_restore_operator_edits_and_external_rows(self):
        # Translate MySQL syntax only. Run the production predicates, fields and
        # parameter order against an in-memory table with the same unique key.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.create_function("IF", 3, lambda cond, yes, no: yes if cond else no)
        db.execute("ATTACH DATABASE ':memory:' AS ads_ai")
        db.execute("""CREATE TABLE ads_ai.drama_ad_copy (
            product_id,content_id,platform,slot_no,copy_id,source,title,body,
            enabled DEFAULT 1,in_pool DEFAULT 1, UNIQUE(product_id,content_id,platform,slot_no))""")

        def translate(sql):
            sql = sql.replace("%s", "?").replace("<=>", "IS")
            sql = sql.replace(
                "ON DUPLICATE KEY UPDATE", "ON CONFLICT(product_id,content_id,platform,slot_no) DO UPDATE SET"
            )
            return re.sub(r"VALUES\((\w+)\)", r"excluded.\1", sql)

        conn = MagicMock()
        conn.begin.side_effect = lambda: db.execute("BEGIN")
        conn.commit.side_effect = db.commit
        conn.rollback.side_effect = db.rollback
        cur = conn.cursor.return_value.__enter__.return_value
        cur.execute.side_effect = lambda sql, args: db.execute(translate(sql), args)
        cur.executemany.side_effect = lambda sql, args: db.executemany(translate(sql), args)

        for cid, platform in (("Ab", "fb"), ("ab", "fb"), ("Ab", "tt")):
            m.publish(conn, cid, platform, pairs(2))
        db.executemany(
            """INSERT INTO ads_ai.drama_ad_copy (product_id,content_id,platform,slot_no,title)
                        VALUES (?,'Ab','fb',?,'external')""",
            [(1479, None), (1479, None), (999, 3)],
        )
        where = " WHERE product_id=1479 AND content_id='Ab' AND platform='fb' AND slot_no=1"
        db.execute(
            "UPDATE ads_ai.drama_ad_copy SET enabled=0,source='edited',title='custom',body='custom'" + where
        )
        db.commit()
        check = "SELECT enabled,in_pool,source,title,body FROM ads_ai.drama_ad_copy" + where
        m.publish(conn, "Ab", "fb", pairs(1))
        self.assertEqual(db.execute(check).fetchone(), (0, 1, "edited", "custom", "custom"))
        m.publish(conn, "Ab", "fb", [])
        self.assertEqual(
            db.execute("SELECT count(*) FROM ads_ai.drama_ad_copy WHERE in_pool=0").fetchone()[0], 2
        )
        self.assertEqual(
            db.execute(
                "SELECT count(*) FROM ads_ai.drama_ad_copy WHERE title='external' AND in_pool=1"
            ).fetchone()[0],
            3,
        )
        replacement = pairs(2)
        replacement[0].update(copy_id="new-id", title="New", body="New body")
        m.publish(conn, "Ab", "fb", replacement)
        m.publish(conn, "Ab", "fb", replacement)
        self.assertEqual(db.execute(check).fetchone(), (0, 1, "ai", "New", "New body"))
        self.assertEqual(
            db.execute("SELECT count(*),sum(in_pool) FROM ads_ai.drama_ad_copy").fetchone(), (9, 9)
        )
