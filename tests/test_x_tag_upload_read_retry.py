import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from features.x_tag_publish import account_snapshot, hit_timing, transport


class RetryReadTest(unittest.TestCase):
    def test_reopens_only_temporary_read_failures(self):
        store = Mock()
        store.get_queue.side_effect = [sqlite3.OperationalError('database is locked'), {}]
        with patch.object(hit_timing.time, 'sleep'):
            hit_timing.assert_due(None, store, 51)
        self.assertEqual(store.get_queue.call_count, 2)
        store.reset_mock()
        store.get_queue.side_effect = sqlite3.OperationalError('no such table')
        with self.assertRaises(sqlite3.OperationalError):
            hit_timing.assert_due(None, store, 51)
        self.assertEqual(store.get_queue.call_count, 1)

    def test_read_once_more_only_for_unavailability(self):
        row = {k: '' for k in account_snapshot.FIELDS}
        row.update(id=14)
        for code, status, count in [('x_accounts_unavailable',503,2), ('permission_denied',403,1),
                                    ('x_account_not_found',404,1), ('x_accounts_unavailable',401,1)]:
            runtime = SimpleNamespace(INTERNAL_TOKEN='test', ServiceError=transport.Error,
                                      normalize_account_scope=lambda a,s: (a,s))
            calls = [transport.Error(code,'',status), {'record':row}]
            with patch.object(transport,'rpc',side_effect=calls) as rpc, patch.object(account_snapshot.time, 'sleep'):
                account_snapshot.install_reader(runtime)
                if count == 2:
                    self.assertEqual(runtime.find_scoped_account_row(14, {}),row)
                    self.assertEqual(rpc.call_args_list[0],rpc.call_args_list[1])
                else:
                    with self.assertRaises(transport.Error):
                        runtime.find_scoped_account_row(14, {})
                self.assertEqual(rpc.call_count,count)
