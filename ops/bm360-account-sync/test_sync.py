import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


# Production is Linux; allow pure-logic tests on the Windows development host.
try:
    import fcntl
except ImportError:
    sys.modules["fcntl"] = types.SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=lambda *_: None)
spec = importlib.util.spec_from_file_location("bm360_sync", Path(__file__).with_name("sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def account(account_id, name, status=1):
    return {"id": "act_" + account_id, "account_id": account_id, "name": name, "account_status": status}


class SnapshotTests(unittest.TestCase):
    def test_all_pages_and_both_edges_are_merged(self):
        get = Mock(side_effect=[
            {"id": sync.BM_ID, "name": "360-Mobimagic"},
            {"data": [account("1", "Own")], "paging": {"next": "opaque", "cursors": {"after": "page2"}}},
            {"data": [account("2", "中文 ' account", 2)]},
            {"data": [account("2", "中文 ' account", 2), account("3", "Shared")]},
        ])
        rows, metadata = sync.collect_accounts("private", get=get)
        self.assertEqual(rows, [("1", "Own", sync.BM_ID, 1), ("2", "中文 ' account", sync.BM_ID, 2), ("3", "Shared", sync.BM_ID, 1)])
        self.assertEqual(metadata["edges"]["owned_ad_accounts"], {"count": 2, "pages": 2})
        self.assertEqual(get.call_args_list[2].args[2]["after"], "page2")

    def test_empty_owned_edge_does_not_skip_shared_accounts(self):
        get = Mock(side_effect=[{"id": sync.BM_ID}, {"data": []}, {"data": [account("3", "Shared")]}])
        rows, _ = sync.collect_accounts("private", get=get)
        self.assertEqual(rows, [("3", "Shared", sync.BM_ID, 1)])

    def test_incomplete_pagination_is_not_a_complete_snapshot(self):
        get = Mock(side_effect=[{"id": sync.BM_ID}, {"data": [], "paging": {"next": "more"}}])
        with self.assertRaisesRegex(sync.SyncError, "pagination_incomplete"):
            sync.collect_accounts("private", get=get)

    def test_partial_scan_failure_never_calls_writer(self):
        get = Mock(side_effect=[{"id": sync.BM_ID}, {"data": [account("1", "Own")]}, sync.SyncError("meta_http_500")])
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(sys, "argv", ["sync.py", "sync", "--state-dir", directory]), \
                patch.object(sync, "settings", return_value={}), \
                patch.object(sync, "load_token", return_value="private"), \
                patch.object(sync, "collect_accounts", side_effect=lambda token: sync.collect_accounts_original(token, get=get)), \
                patch.object(sync, "write_snapshot") as write, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sync.main(), 1)
            write.assert_not_called()
            receipt = json.loads((Path(directory) / "sync-latest.json").read_text())
            self.assertEqual(receipt["status"], "failed")
            self.assertFalse((Path(directory) / "last-success.json").exists())

    def test_failed_batch_rolls_back_without_stale_deletion(self):
        connection, cursor = Mock(), Mock()
        connection.cursor.return_value.__enter__ = Mock(return_value=cursor)
        connection.cursor.return_value.__exit__ = Mock(return_value=False)
        cursor.executemany.side_effect = RuntimeError("database failure")
        with patch.object(sync, "writer", return_value=connection):
            with self.assertRaises(RuntimeError):
                sync.write_snapshot({}, [("1", "Name", sync.BM_ID, 1)], "2026-12-01 00:00:00.000001")
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        cursor.execute.assert_not_called()

    def test_replica_mismatch_is_reported_without_writer_replay(self):
        with patch.object(sync, "read_rows", return_value=[]), patch.object(sync.time, "sleep"), \
                patch.object(sync, "write_snapshot") as write:
            with self.assertRaisesRegex(sync.SyncError, "replica_mismatch"):
                sync.verify_snapshot({}, [("1", "Name", sync.BM_ID, 1)], "2026-12-01 00:00:00.000001")
            write.assert_not_called()


sync.collect_accounts_original = sync.collect_accounts

if __name__ == "__main__":
    unittest.main()
