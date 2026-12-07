import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("sample_publish", Path(__file__).with_name("publish_sample.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

ACCOUNT = {"id":"tt_test", "open_id":"open-for-target", "username":"target"}
GRANT = {"access_token":"SECRET-NOT-IN-LEDGER"}


class FakeClient:
    def __init__(self, result=None, error=None):
        self.result = result if result is not None else {"share_id":"share-123", "_request_id":"request-123"}
        self.error, self.calls = error, []

    def call(self, endpoint, token, body=None, params=None):
        self.calls.append((endpoint, body, params))
        if self.error:
            raise self.error
        return self.result


class PublishingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/"receipts.sqlite3"
        self.ledger = m.Ledger(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_submission_has_expected_account_asset_and_test_caption(self):
        client = FakeClient()
        receipt, sent = m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-001")
        self.assertTrue(sent)
        self.assertEqual(receipt["share_id"], "share-123")
        body = client.calls[0][1]
        self.assertEqual(body["business_id"], ACCOUNT["open_id"])
        self.assertEqual(body["video_url"], m.SAMPLE_URL)
        self.assertTrue(body["post_info"]["caption"].startswith("[TEST]"))
        self.assertFalse(body["post_info"]["disable_comment"])
        self.assertNotIn(GRANT["access_token"].encode(), self.path.read_bytes())

    def test_same_or_new_operation_reuses_pending_receipt_without_resubmission(self):
        client = FakeClient()
        m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-001")
        for operation in ("smoke-001", "smoke-002"):
            receipt, sent = m.submit(self.ledger, client, ACCOUNT, GRANT, operation)
            self.assertFalse(sent)
            self.assertEqual(receipt["operation"], "smoke-001")
        self.assertEqual(len(client.calls), 1)

    def test_unknown_transport_outcome_is_never_retried(self):
        client = FakeClient(error=TimeoutError())
        receipt, _ = m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-001")
        self.assertEqual(receipt["status"], "OUTCOME_UNKNOWN")
        _, sent = m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-002")
        self.assertFalse(sent)
        self.assertEqual(len(client.calls), 1)

    def test_interruption_retains_submitting_reservation(self):
        client = FakeClient(error=KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-001")
        restarted = m.Ledger(self.path)
        receipt, sent = m.submit(restarted, client, ACCOUNT, GRANT, "smoke-002")
        self.assertFalse(sent)
        self.assertEqual(receipt["status"], "SUBMITTING")

    def test_explicit_rejection_keeps_platform_request_id(self):
        client = FakeClient(error=m.TestError("platform_rejected", "request-failed", "40001"))
        receipt, _ = m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-001")
        self.assertEqual(receipt["status"], "REJECTED")
        self.assertEqual(receipt["request_id"], "request-failed")
        self.assertEqual(receipt["platform_code"], "40001")

    def test_missing_share_id_preserves_ambiguous_outcome(self):
        receipt, _ = m.submit(self.ledger, FakeClient(result={}), ACCOUNT, GRANT, "smoke-001")
        self.assertEqual(receipt["status"], "OUTCOME_UNKNOWN")

    def test_operation_cannot_be_reassigned_to_another_account(self):
        client = FakeClient()
        m.submit(self.ledger, client, ACCOUNT, GRANT, "smoke-001")
        with self.assertRaises(m.TestError):
            m.submit(self.ledger, client, {**ACCOUNT,"open_id":"other"}, GRANT, "smoke-001")
        self.assertEqual(len(client.calls), 1)

    def test_public_complete_without_post_ids_keeps_polling_original_share(self):
        receipt, _ = m.submit(self.ledger, FakeClient(), ACCOUNT, GRANT, "smoke-001")
        client = FakeClient(result={"status":"PUBLISH_COMPLETE", "post_ids":[]})
        receipt = m.reconcile(self.ledger, client, ACCOUNT, GRANT, receipt)
        self.assertEqual(m.public_receipt(receipt)["post_urls"], [])
        client.result = {"status":"PUBLISH_COMPLETE", "post_ids":["9876543210"]}
        receipt = m.reconcile(self.ledger, client, ACCOUNT, GRANT, receipt)
        self.assertEqual(client.calls[1][2]["publish_id"], "share-123")
        self.assertEqual(m.public_receipt(receipt)["post_urls"], ["https://www.tiktok.com/@target/video/9876543210"])

    def test_wrong_identity_and_unknown_status_preserve_receipt(self):
        receipt, _ = m.submit(self.ledger, FakeClient(), ACCOUNT, GRANT, "smoke-001")
        client = FakeClient(result={"status":"UNKNOWN"})
        with self.assertRaises(m.TestError):
            m.reconcile(self.ledger, client, {**ACCOUNT,"open_id":"other"}, GRANT, receipt)
        self.assertEqual(client.calls, [])
        with self.assertRaises(m.TestError):
            m.reconcile(self.ledger, client, ACCOUNT, GRANT, receipt)
        self.assertEqual(self.ledger.get("smoke-001")["share_id"], "share-123")
        self.assertEqual(self.ledger.get("smoke-001")["status"], "PROCESSING")


if __name__ == "__main__":
    unittest.main()
