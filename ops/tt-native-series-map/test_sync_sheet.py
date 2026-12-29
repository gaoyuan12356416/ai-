import datetime as dt
import json
import unittest
from unittest.mock import MagicMock

import sync_sheet as sync


def source(count=4, rev=21):
    rows = [list(sync.HEADERS)] + [[None] * 11 for _ in range(count - 1)]
    rows[1] = [None, "aB1", "剧", "a", "007720603219180786696 ", "TT", "es",
               None, "2026-12-19", "已发布", "  注\n📝 "]
    rows[-1] = rows[1].copy()

    def get(path, **params):
        if path == "/metainfo":
            return {"properties": {"revision": rev}, "sheets": [
                {"sheetId": sync.SHEET, "rowCount": count, "columnCount": 22}]}
        area = path.split("/")[-1]
        first, last = map(int, area.split("!A")[1].split(":K"))
        return {"revision": rev, "valueRange": {"revision": rev, "range": area,
                                                 "values": rows[first-1:last]}}
    return rows, get


class SheetTests(unittest.TestCase):
    def test_read_all_pages_keep_duplicate_ids_remarks_empty_columns_and_raw(self):
        source_rows, get = source(501)
        rev, rows = sync.read_pages(get)
        records, warnings = sync.prepare(rev, rows, dt.datetime.now())
        self.assertEqual([r[0] for r in records], [2, 501])
        self.assertEqual(warnings, [])
        obj = dict(zip(sync.COLUMNS, records[0]))
        self.assertEqual(obj["tt_series_id"], "007720603219180786696")
        self.assertEqual(obj["remark"], "  注\n📝 ")
        self.assertEqual(obj["upload_date"], dt.date(2026, 12, 19))
        self.assertIsNone(obj["internal_resource_id"])
        self.assertIsNone(obj["tt_account"])
        self.assertEqual(json.loads(obj["raw_values"]), source_rows[1])

    def test_incomplete_edit_keeps_the_row(self):
        original, get = source()
        original[2][8] = "待定"
        original[2][10] = "补充"
        rev, rows = sync.read_pages(get)
        records, warnings = sync.prepare(rev, rows, dt.datetime.now())
        self.assertEqual(warnings, ["I3"])
        self.assertEqual(len(records), 3)
        self.assertEqual(json.loads(records[1][-4]), original[2])

    def test_reject_changed_revision_or_short_page_or_wrong_headers(self):
        original, get = source(502)
        for failure in ("revision", "short", "header"):
            def changed(path, **params):
                data = get(path, **params)
                if "A501" in path:
                    if failure == "revision":
                        data["revision"] += 1
                    if failure == "short":
                        data["valueRange"]["values"].pop()
                return data
            if failure == "header":
                original[0][4] = "改列"
            with self.subTest(failure=failure), self.assertRaises(sync.SyncError):
                sync.read_pages(changed)

    def test_no_partial_publish_on_write_failure(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = ("ads_ai", 0)
        cur.execute.side_effect = [1, RuntimeError("retire failed")]
        with self.assertRaises(RuntimeError):
            sync.publish(conn, [(2,)], dt.datetime.now())
        cur.executemany.assert_called_once()
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
        conn.close.assert_called_once()

    def test_wrong_destination_is_rejected(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = ("other", 0)
        with self.assertRaises(sync.SyncError):
            sync.publish(conn, [(2,)], dt.datetime.now())
        cur.executemany.assert_not_called()
        self.assertEqual(cur.execute.call_count, 1)


if __name__ == "__main__":
    unittest.main()
