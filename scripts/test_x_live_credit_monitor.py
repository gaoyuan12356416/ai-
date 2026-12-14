from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import x_live_credit_monitor as monitor


def row(identity=1, status='active', approved=1, expiry='2026-10-19T20:00:00Z'):
    return {'id': identity, 'x_user_id': str(identity), 'status': status,
            'publish_approved': approved, 'access_expires_at': expiry}


class ProductionCreditsTest(unittest.TestCase):
    def test_only_active_approved_and_latest_token_selected(self):
        selected, refresh = monitor.select_account([
            row(1, expiry='2026-10-18T00:00:00Z'), row(2),
            row(3, status='disabled', expiry='2027-01-01T00:00:00Z'),
            row(4, approved=0, expiry='2027-01-01T00:00:00Z')], monitor.epoch('2026-10-19T03:00:00Z'))
        self.assertEqual(selected['id'], 2)
        self.assertFalse(refresh)

    def test_expired_token_requires_existing_service_refresh(self):
        self.assertTrue(monitor.select_account([row()], monitor.epoch('2026-10-19T20:00:00Z'))[1])
        with self.assertRaises(monitor.MonitorError):
            monitor.select_account([row(status='revoked')], 0)

    def test_test_app_or_changed_production_app_is_refused(self):
        with patch.object(monitor, 'live_environment', return_value=({'X_CLIENT_ID': 'new-test-app'}, 9)), \
             patch.object(monitor, 'account_rows') as accounts:
            with self.assertRaisesRegex(monitor.MonitorError, 'rebind_required'):
                monitor.production_balance({'expected_client_id_sha256': hashlib.sha256(b'production-app').hexdigest()})
            accounts.assert_not_called()

    def test_production_balance_delegates_to_owner_without_local_token_access(self):
        env = {'X_CLIENT_ID': 'production-app'}
        fingerprint = hashlib.sha256(b'production-app').hexdigest()
        live = {'status': 'live', 'app_fingerprint': fingerprint,
                'total_balance': '85.09', 'prepaid_balance': '85.09', 'free_balance': '0'}
        with patch.object(monitor, 'live_environment', return_value=(env, 9)), \
             patch.object(monitor, 'owner_credits', return_value=live) as fetch, \
             patch.object(monitor, 'account_rows') as accounts, \
             patch.object(monitor, 'refresh_if_needed') as refresh:
            balance, evidence = monitor.production_balance({'expected_client_id_sha256': fingerprint})
        fetch.assert_called_once_with(env)
        accounts.assert_not_called()
        refresh.assert_not_called()
        self.assertEqual(evidence['service'], 'x-post-automation.service')
        self.assertEqual(balance['total_balance'], '85.09')

    def test_failure_after_three_checks_only_once_and_no_fake_zero(self):
        state = {'last_balance': {'total_balance': '85.09'}}
        sender = Mock(return_value={'status': 'sent', 'message_id': 'test'})
        for _ in range(5):
            monitor.failure(state, 'network_error', persist=lambda s: None, sender=sender)
        sender.assert_called_once()
        self.assertEqual(state['last_balance']['total_balance'], '85.09')
        self.assertIn('当前余额未知', sender.call_args.args[0])

    def test_changed_app_alert_immediate(self):
        sender = Mock(return_value={'status': 'sent'})
        monitor.failure({}, 'production_app_changed_rebind_required', persist=lambda s: None, sender=sender)
        sender.assert_called_once()

    def test_unknown_failure_alert_not_retried(self):
        state = {'consecutive_failures': 3}
        sender = Mock(side_effect=TimeoutError())
        monitor.failure(state, 'error', persist=lambda s: None, sender=sender)
        monitor.failure(state, 'error', persist=lambda s: None, sender=sender)
        sender.assert_called_once()

    def test_production_message_identifies_correct_scope_and_server(self):
        result = monitor.live_message({'total_balance': '85.09', 'prepaid_balance': '85.09', 'free_balance': '0'}, True)
        self.assertIn('AI 后台当前运行', result)
        self.assertIn('不依赖电脑或 Codex', result)
        self.assertNotIn('新 App 所属', result)


class HourlyReminderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = {'threshold_usd': '300', 'app_name': 'Lisa API', 'feishu': {}}
        (self.root / 'config.json').write_text(json.dumps(config))
        self.sender = Mock(return_value={'status': 'sent', 'message_id': 'receipt'})
        if sys.platform == 'win32':
            # Only the CPU host supports flock and directory fsync.
            lock = patch.dict(sys.modules, {'fcntl': Mock(LOCK_EX=2, LOCK_NB=4)})
            save = patch.object(monitor.common, 'save', lambda p, v: p.write_text(json.dumps(v)))
            for stub in (lock, save):
                stub.start()
                self.addCleanup(stub.stop)

    def run_check(self, time, amount, notify=True):
        # Run a fresh invocation against persisted state, as the hourly oneshot does.
        balance = {'total_balance': amount, 'prepaid_balance': amount, 'free_balance': '0'}
        argv = ['monitor', '--notify'] if notify else ['monitor']
        output = io.StringIO()
        with patch.object(monitor, 'ROOT', self.root), patch.object(sys, 'argv', argv), \
             patch.object(monitor, 'production_balance', return_value=(balance, {})), \
             patch.object(monitor.common, 'now', return_value='2026-12-14T' + time + '+00:00'), \
             patch.object(monitor, 'send_alert', self.sender), \
             patch.object(monitor.os, 'umask'), redirect_stdout(output):
            code = monitor.main()
        status = json.loads(output.getvalue())['status']
        self.assertEqual(code, 2 if status == 'delivery_unknown' else 0)
        return status

    def test_hourly_low_balance_jitter_recovery_and_same_hour_reruns(self):
        self.assertEqual(self.run_check('14:00:08', '300.00'), 'healthy')
        self.assertEqual(self.run_check('15:00:29', '299.99'), 'notification_sent')
        self.assertEqual(self.run_check('15:30:00', '300.01'), 'healthy')
        self.assertEqual(self.run_check('15:55:00', '260'), 'low_already_notified')
        self.assertEqual(self.run_check('16:00:02', '250'), 'notification_sent')
        self.assertEqual(self.run_check('17:00:12', '0'), 'notification_sent')
        self.assertEqual(self.run_check('18:00:16', '300'), 'healthy')
        self.assertEqual(self.run_check('19:00:09', '299.99'), 'notification_sent')
        self.assertEqual(self.sender.call_count, 4)
        self.assertEqual(len({call.args[2] for call in self.sender.call_args_list}), 4)
        self.assertIn('每小时提醒一次', self.sender.call_args.args[1])
        self.assertIn('$300', self.sender.call_args.args[1])

    def test_silent_check_does_not_consume_hour(self):
        self.assertEqual(self.run_check('02:01:00', '270', notify=False), 'low_pending')
        self.sender.assert_not_called()
        self.assertEqual(self.run_check('02:02:00', '270'), 'notification_sent')
        self.assertEqual(self.run_check('02:03:00', '265'), 'low_already_notified')
        self.sender.assert_called_once()

    def test_uncertain_delivery_is_preserved_without_replaying_that_hour(self):
        self.sender.side_effect = [TimeoutError(), {'status': 'sent', 'message_id': 'later'}]
        self.assertEqual(self.run_check('01:00:02', '240'), 'delivery_unknown')
        self.assertEqual(self.run_check('01:01:00', '230'), 'delivery_unknown')
        self.sender.assert_called_once()
        first = self.sender.call_args.args[2]
        self.assertEqual(self.run_check('02:00:01', '225'), 'notification_sent')
        self.assertNotEqual(first, self.sender.call_args.args[2])
        state = json.loads((self.root / 'data/state.json').read_text())
        self.assertEqual(state['unresolved_hourly_alerts'][0]['uuid'], first)
        self.assertEqual(state['episode']['message_id'], 'later')


if __name__ == '__main__':
    unittest.main()
