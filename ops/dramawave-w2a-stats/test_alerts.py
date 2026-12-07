import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest

import alerts

NOW = dt.datetime(2026, 12, 7, 15, 10, tzinfo=alerts.BEIJING).timestamp()


def healthy(now=NOW):
    return {'read_error': None,
            'snapshot': {'updated_at': alerts.timestamp(now - 450), 'last_attempt_at': alerts.timestamp(now - 600),
                         'stale': 0, 'scope_valid': 1, 'last_error': None, 'history_last_error': None,
                         'history_next_day': '2026-11-03'},
            'units': {'refresh_service': {'LoadState': 'loaded', 'ActiveState': 'inactive', 'Result': 'success'},
                      'refresh_timer': {'ActiveState': 'active'}, 'api_service': {'ActiveState': 'active'}}}


def failed(now=NOW):
    item = healthy(now)
    item['units']['refresh_service'].update(ActiveState='failed', Result='exit-code')
    item['snapshot'].update(stale=1, last_error='source_read_failed')
    return item


class Sender:
    def __init__(self):
        self.sent = []
        self.found = None
        self.prepare_error = False
        self.send_error = False
        self.rejected = False

    def prepare(self):
        if self.prepare_error:
            raise RuntimeError('private credential details must not escape')

    def send(self, event):
        self.sent.append(copy.deepcopy(event))
        if self.send_error:
            raise TimeoutError('private request details')
        return {'code': 999, 'data': None} if self.rejected else {'code': 0, 'data': {'message_id': 'om_' + event['id']}}

    def find(self, event, now):
        return self.found


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = {'state_dir': self.tmp.name, 'stale_after_seconds': 5400, 'remind_after_seconds': 14400}
        self.sender = Sender()

    def check(self, observation, now=NOW):
        return alerts.check(self.config, observation=observation, now=now, sender=self.sender)

    def ledger(self):
        return json.loads((Path(self.tmp.name) / 'alerts.json').read_text(encoding='utf-8'))

    def test_healthy_and_ordinary_inflight_refresh_are_silent(self):
        self.assertEqual(self.check(healthy())['confirmed'], [])
        item = healthy()
        item['units']['refresh_service']['ActiveState'] = 'activating'
        item['snapshot']['stale'] = 1
        self.assertIsNone(self.check(item)['level'])
        self.assertEqual(self.sender.sent, [])

    def test_failure_deduplicates_repeats_reminds_and_recovers_once(self):
        self.check(failed())
        self.check(failed(), NOW + 300)
        self.assertEqual(len(self.sender.sent), 1)
        self.check(failed(NOW + 14400), NOW + 14400)
        self.assertEqual(len(self.sender.sent), 2)
        self.assertEqual(self.sender.sent[-1]['kind'], 'reminder')
        self.check(healthy(NOW + 14700), NOW + 14700)
        self.check(healthy(NOW + 15000), NOW + 15000)
        self.assertEqual(len(self.sender.sent), 3)
        self.assertEqual(self.sender.sent[-1]['kind'], 'recovery')
        self.assertIsNone(self.ledger()['incident'])

    def test_silent_timer_stop_is_detected_by_snapshot_age(self):
        item = healthy()
        item['units']['refresh_timer']['ActiveState'] = 'inactive'
        item['snapshot']['updated_at'] = alerts.timestamp(NOW - 5400)
        self.assertEqual(self.check(item)['level'], 'error')
        self.assertIn('90 分钟', self.sender.sent[0]['text'])

    def test_history_failure_is_a_warning_and_escalates_if_recent_data_fails(self):
        item = healthy()
        item['snapshot']['history_last_error'] = 'source_read_failed'
        self.assertEqual(self.check(item)['level'], 'warning')
        self.assertIn('近期数据已更新', self.sender.sent[0]['text'])
        self.assertEqual(self.check(failed(), NOW + 300)['level'], 'error')
        self.assertEqual(len(self.sender.sent), 2)

    def test_running_retry_does_not_send_premature_recovery(self):
        self.check(failed())
        item = healthy()
        item['units']['refresh_service']['ActiveState'] = 'activating'
        item['snapshot']['stale'] = 1
        self.check(item, NOW + 300)
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIsNotNone(self.ledger()['incident'])

    def test_ledger_and_confirmed_receipts_survive_a_new_checker_instance(self):
        self.check(failed())
        other = Sender()
        alerts.check(self.config, observation=failed(), now=NOW + 300, sender=other)
        self.assertEqual(other.sent, [])
        self.assertTrue(next(iter(self.ledger()['events'].values()))['message_id'])

    def test_send_intent_is_durable_before_network_write(self):
        original = self.sender.send
        def inspected(event):
            saved = next(iter(self.ledger()['events'].values()))
            self.assertEqual(saved['status'], 'submitting')
            self.assertEqual(saved['id'], event['id'])
            return original(event)
        self.sender.send = inspected
        self.check(failed())

    def test_unknown_send_reconciles_without_duplicate(self):
        self.sender.send_error = True
        self.assertEqual(self.check(failed())['status'], 'delivery_failed')
        self.sender.send_error = False
        self.sender.found = 'om_original'
        self.check(failed(), NOW + 300)
        self.assertEqual(len(self.sender.sent), 1)
        event = next(iter(self.ledger()['events'].values()))
        self.assertEqual(event['message_id'], 'om_original')
        self.assertTrue(event['reconciled'])

    def test_unknown_send_uses_same_uuid_and_frozen_text_inside_dedup_window(self):
        self.sender.send_error = True
        self.check(failed())
        self.sender.send_error = False
        self.check(failed(), NOW + 300)
        self.assertEqual(len(self.sender.sent), 2)
        self.assertEqual(self.sender.sent[0]['id'], self.sender.sent[1]['id'])
        self.assertEqual(self.sender.sent[0]['text'], self.sender.sent[1]['text'])

    def test_unknown_send_is_not_replayed_after_dedup_window_or_block_recovery(self):
        self.sender.send_error = True
        self.check(failed())
        self.sender.send_error = False
        self.check(failed(NOW + 3600), NOW + 3600)
        self.assertEqual(len(self.sender.sent), 1)
        self.check(healthy(NOW + 3900), NOW + 3900)
        self.assertEqual(len(self.sender.sent), 2)
        self.assertEqual(self.sender.sent[-1]['kind'], 'recovery')
        self.assertTrue(any(e['status'] == 'unknown' for e in self.ledger()['events'].values()))

    def test_token_failure_can_retry_without_exposing_secrets(self):
        self.sender.prepare_error = True
        self.check(failed())
        self.assertEqual(self.sender.sent, [])
        self.assertNotIn('private credential', json.dumps(self.ledger()))
        self.sender.prepare_error = False
        self.check(failed(), NOW + 300)
        self.assertEqual(len(self.sender.sent), 1)

    def test_known_rejected_delivery_does_not_become_unknown(self):
        self.sender.rejected = True
        self.check(failed())
        self.assertEqual(next(iter(self.ledger()['events'].values()))['status'], 'rejected')
        self.sender.rejected = False
        self.check(failed(), NOW + 300)
        self.assertEqual(len(self.sender.sent), 2)

    def test_new_failure_after_recovery_creates_a_new_incident(self):
        self.check(failed())
        self.check(healthy(), NOW + 10)
        self.check(failed(), NOW + 20)
        self.assertEqual(len(self.sender.sent), 3)
        self.assertNotEqual(self.sender.sent[0]['incident_id'], self.sender.sent[2]['incident_id'])

    def test_missing_and_unreadable_snapshots_alert(self):
        item = healthy()
        item['snapshot'] = {}
        self.assertEqual(self.check(item)['level'], 'error')
        item['read_error'] = 'OperationalError'
        self.assertEqual(alerts.classify(item, NOW, self.config)['level'], 'error')


if __name__ == '__main__':
    unittest.main()
