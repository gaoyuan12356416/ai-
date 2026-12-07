"""Regression tests for App drift, stale billing tokens and owner-only refresh."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.x_accounts import credits
import x_live_credit_monitor as monitor


class OwnerCreditsTest(unittest.TestCase):
    def setUp(self):
        self.rows = [{'id': 1, 'x_user_id': '11', 'access_expires_at': '2000'}]
        self.tokens = {'11': {'access_token': 'current-secret', 'oauth_client_id_sha256': 'current'}}
        self.runtime = types.SimpleNamespace(
            current_app_fingerprint=lambda: 'current', OAUTH_APP_NAME='Lisa API',
            _DB_LOCK=contextlib.nullcontext(), account_lock=lambda _: contextlib.nullcontext(),
            db_connect=lambda: types.SimpleNamespace(execute=lambda _: self.rows, close=lambda: None),
            read_token_file=lambda uid: self.tokens[uid], parse_iso_epoch=float, now_epoch=lambda: 1000,
            verify_account=mock.Mock(), ServiceError=RuntimeError,
            os=types.SimpleNamespace(environ={'X_BILLING_BEARER_TOKEN': 'stale-secret'}))
        self.balance = {'total_balance': '416.83', 'prepaid_balance': '416.83', 'free_balance': '0'}

    def test_current_grant_ignores_stale_billing_and_does_not_refresh(self):
        with mock.patch.object(credits, 'fetch_balance', return_value=self.balance) as fetch:
            result = credits.fetch_owner_credits(self.runtime)
        fetch.assert_called_once_with('current-secret')
        self.runtime.verify_account.assert_not_called()
        self.assertEqual(result['status'], 'live')
        self.assertNotIn('secret', json.dumps(result))

    def test_wrong_app_is_not_queried_or_refreshed(self):
        self.tokens['11']['oauth_client_id_sha256'] = 'old-app'
        with mock.patch.object(credits, 'fetch_balance') as fetch:
            self.assertEqual(credits.fetch_owner_credits(self.runtime)['status'], 'unavailable')
        fetch.assert_not_called()
        self.runtime.verify_account.assert_not_called()

    def test_expired_token_uses_owner_refresh_and_reads_rotated_token(self):
        self.rows[0]['access_expires_at'] = '900'
        self.runtime.verify_account.side_effect = lambda *a, **k: self.tokens['11'].update(access_token='rotated-secret')
        with mock.patch.object(credits, 'fetch_balance', return_value=self.balance) as fetch:
            self.assertEqual(credits.fetch_owner_credits(self.runtime)['status'], 'live')
        fetch.assert_called_once_with('rotated-secret')
        self.assertTrue(self.runtime.verify_account.call_args.kwargs['only_refresh_required'])

    def test_refresh_failure_stays_unknown_without_leaking_error(self):
        self.rows[0]['access_expires_at'] = '900'
        self.runtime.verify_account.side_effect = RuntimeError('secret')
        with mock.patch.object(credits, 'fetch_balance') as fetch:
            result = credits.fetch_owner_credits(self.runtime)
        fetch.assert_not_called()
        self.assertEqual(result['status'], 'unavailable')
        self.assertNotIn('total_balance', result)
        self.assertNotIn('secret', json.dumps(result))

    def test_billing_only_requires_matching_app(self):
        self.rows.clear()
        self.runtime.os.environ['X_BILLING_CLIENT_ID_SHA256'] = 'current'
        with mock.patch.object(credits, 'fetch_balance', return_value=self.balance):
            result = credits.fetch_owner_credits(self.runtime)
        self.assertEqual(result['token_source'], 'production_app_billing')

    def test_transient_upstream_error_not_retried_as_other_account(self):
        self.rows.append(dict(self.rows[0], id=2))
        with mock.patch.object(credits, 'fetch_balance', side_effect=urllib.error.HTTPError('url', 429, 'secret', {}, None)) as fetch:
            result = credits.fetch_owner_credits(self.runtime)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result['status'], 'unavailable')


class MonitorCreditsTest(unittest.TestCase):
    def test_monitor_reuses_owner_and_rejects_cross_app_response(self):
        env = {'X_CLIENT_ID': 'current'}
        fingerprint = hashlib.sha256(b'current').hexdigest()
        cfg = {'expected_client_id_sha256': fingerprint}
        dto = {'status': 'live', 'app_fingerprint': fingerprint,
               'total_balance': '1', 'prepaid_balance': '1', 'free_balance': '0'}
        with mock.patch.object(monitor, 'live_environment', return_value=(env, 123)), mock.patch.object(monitor, 'owner_credits', return_value=dto):
            self.assertEqual(monitor.production_balance(cfg)[0]['total_balance'], '1')
            dto['app_fingerprint'] = 'old'
            with self.assertRaisesRegex(monitor.MonitorError, 'app_mismatch'):
                monitor.production_balance(cfg)

    def test_monitor_rejects_app_change_during_read(self):
        cfg = {'expected_client_id_sha256': hashlib.sha256(b'current').hexdigest()}
        with mock.patch.object(monitor, 'live_environment', side_effect=[({'X_CLIENT_ID': 'current'}, 1), ({'X_CLIENT_ID': 'new'}, 2)]), mock.patch.object(monitor, 'owner_credits', return_value={}):
            with self.assertRaisesRegex(monitor.MonitorError, 'changed_during'):
                monitor.production_balance(cfg)


if __name__ == '__main__':
    unittest.main()
