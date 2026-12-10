from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from features.tt_promotion import channels, follower_sync


class FollowerSyncTests(unittest.TestCase):
    def test_all_members_use_directory_counts_and_keep_tenants_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "directory.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE promotion_channel_directory(tenant,account_ids_json)")
                db.execute("CREATE TABLE ttp_backend_binding(tenant,channel_id,payload)")
                db.executemany("INSERT INTO promotion_channel_directory VALUES (?,?)",
                               [("A", '["1","2","3"]'), ("B", '["1"]'), ("C", "[]")])
                binding = dict(native_channel=True, channel_id="3", display_name="New account",
                               username="new", backend_authorized=True)
                db.execute("INSERT INTO ttp_backend_binding VALUES (?,?,?)", ("A", "3", json.dumps(binding)))
            url = "https://www.tiktok.com/@old"
            facts = {"items": [{"account_id": "1", "account_name": "Old", "account_link": url, "fan_count": 9}]}
            bios = {url: {"followers": 30, "followers_source": "statsV2"},
                    "https://www.tiktok.com/@new": {"followers": 0, "followers_source": "statsV2"}}
            with patch.object(channels, "promotion_db", return_value=path), \
                    patch.object(channels, "public_accounts", return_value=facts), \
                    patch("features.tt_promotion.backend_auth.legacy_identities", return_value={}), \
                    patch.object(follower_sync.homepage_bios, "snapshot", return_value=bios), \
                    patch.object(follower_sync.profiles, "account_followers", return_value={}):
                result = follower_sync.directory_rows()
                self.assertEqual(result["A"], [("A", 1, "Old", "", 30), ("A", 2, "2", "", None),
                                               ("A", 3, "New account", "new", 0)])
                self.assertEqual(result["B"], [("B", 1, "Old", "", 30)])
                self.assertEqual(result["C"], [])
                follower_sync.export_snapshot()
                exported = json.loads((path.parent / follower_sync.FILENAME).read_text(encoding="utf-8"))
                self.assertEqual(exported["tenants"]["A"], [list(row) for row in result["A"]])
                self.assertTrue(exported["synced_at_utc"].endswith("+00:00"))
                bios.clear()
                self.assertEqual(follower_sync.directory_rows()["A"][0][-1], 9)
                with patch.object(follower_sync, "RAW_DIR", path.parent):
                    (path.parent / "socialkit-fans.json").write_text('{"1":0}', encoding="utf-8")
                    self.assertEqual(follower_sync.directory_rows()["A"][0][-1], 0)

    def test_transaction_commits_after_all_tenants_only(self):
        db = MagicMock()
        cur = db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = ("ads_ai", 0)
        snapshot = {"A": [("A", 8, "Kitty", "example", 0)], "B": []}
        follower_sync.write_snapshot(db, snapshot, "stamp")
        cur.executemany.assert_called_once_with(follower_sync.UPSERT, [("A", 8, "Kitty", "example", 0, "stamp")])
        self.assertEqual(cur.execute.call_args.args[1], ("B", "stamp"))
        db.commit.assert_called_once()
        db.commit.reset_mock()
        cur.executemany.side_effect = RuntimeError("write failed")
        with self.assertRaises(RuntimeError):
            follower_sync.write_snapshot(db, snapshot, "retry")
        db.commit.assert_not_called()
        cur.fetchone.return_value = ("ads_ai", 1)
        with self.assertRaisesRegex(RuntimeError, "writable"):
            follower_sync.write_snapshot(db, snapshot, "retry")
        db.commit.assert_not_called()
