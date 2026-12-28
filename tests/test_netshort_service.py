"""Service boundary tests with real SQLite snapshots and no network access."""
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, call

from features.netshort.provider import Provider, ProviderError
from features.netshort.service import Problem, Service


ENV = {
    "NETSHORT_BASE_URL": "https://open-test.netshortpay.com/cps/open/v1/",
    "NETSHORT_CLIENT_ID": "test-app",
    "NETSHORT_CLIENT_SECRET": "fixture-only",
    "NETSHORT_CHANNELS": "CH1, CH2, CH1",
}
DAY = "2026-12-01"
APP = {"requestId": "req1", "channelNo": "CH1", "linkType": 2}
RECEIPT = {"linkId": "2101105346099310600", "linkUrl": "https://link.invalid/1"}


def actor(tenant="alpha", uid="u1", library=False, report=False, admin=False):
    return dict(tenant_key=tenant, user_id=uid, is_admin=admin,
                permissions=dict(netshort_library=library, netshort_report=report))


ADMIN = actor(uid="admin", admin=True)
LIBRARY = actor(library=True)
REPORT = actor(report=True)
BOTH = actor(library=True, report=True)
OTHER_TENANT = actor(tenant="beta", library=True, report=True)


class NetShortServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.up = Mock(spec=Provider)
        self.service = Service(self.root, ENV, self.up)

    def denied(self, status, who, route, query=None, body=None):
        with self.assertRaises(Problem) as caught:
            self.service.handle(who, route, query or {}, body)
        self.assertEqual(caught.exception.status, status)

    def sync(self, kind, start=DAY, end=DAY):
        accepted = self.service.handle(ADMIN, "sync", {}, dict(kind=kind, start=start, end=end))
        self.assertTrue(accepted["accepted"])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.service.handle(ADMIN, "status", {})["sync"][kind]
            if state["state"] != "running":
                return state
            time.sleep(.01)
        self.fail("Job did not finish: " + kind)

    def test_unconfigured_and_invalid_endpoints_never_contact_provider(self):
        for url in ("", "http://nonsecure.invalid", "https://host.invalid?test=1",
                    "https://user:pass@host.invalid", "https://host.invalid/incorrect"):
            self.service = Service(self.root, dict(ENV, NETSHORT_BASE_URL=url), self.up)
            state = self.service.handle(ADMIN, "status", {})
            self.assertFalse(state["configured"])
            self.assertEqual(state["environment"], "unconfigured")
            self.assertEqual(state["channels"], [])
            self.assertNotIn(ENV["NETSHORT_CLIENT_SECRET"], json.dumps(state))
            self.denied(503, ADMIN, "sync", body={"kind": "catalog"})
            self.denied(503, LIBRARY, "links", body=APP)
            self.denied(503, LIBRARY, "materials", {"shortPlayId": "1"})
            self.assertEqual(self.service.handle(LIBRARY, "links", {})["total"], 0)
        self.service = Service(self.root, {}, self.up)
        self.service.scheduled()  # No credentials means no scheduled work.
        self.assertEqual(self.up.mock_calls, [])

    def test_grants_are_separate_and_require_cookie_identity(self):
        for user in (actor(), actor(tenant="", admin=True), actor(uid="", library=True),
                     {"tenant_key": "x", "user_id": "1", "permissions": {"netshort_library": "true"}}):
            self.denied(403, user, "status")
        for route in ("catalog", "info", "episodes", "materials", "link", "links"):
            self.denied(403, REPORT, route)
        for route in ("summary", "detail", "campaign", "orders"):
            self.denied(403, LIBRARY, route)
        self.denied(403, REPORT, "links", body=APP)
        self.denied(403, BOTH, "summary")
        self.denied(403, BOTH, "sync", body={"kind": "catalog", "is_admin": True})
        self.denied(403, LIBRARY, "links", body=dict(APP, channelNo="OTHER"))
        self.assertEqual(self.service.handle(REPORT, "status", {})["channels"], [])
        library = self.service.handle(LIBRARY, "status", {})
        self.assertEqual(library["channels"], ["CH1", "CH2"])
        self.assertFalse(library["canReport"])
        self.assertFalse(library["canManage"])
        self.assertEqual(library["environment"], "test")
        self.assertEqual(self.up.mock_calls, [])

    def test_catalog_status_and_on_demand_media(self):
        self.up.catalog.side_effect = [
            [{"shortPlayId": "1", "language": "es", "disk_path": [{"url": "temporary"}]}],
            [{"shortPlayId": "2", "language": "en"}],
        ]
        self.assertEqual(self.sync("catalog")["count"], 2)
        self.assertEqual(self.up.catalog.call_args_list, [call(1, "all"), call(0, "all")])
        self.assertEqual(self.service.handle(LIBRARY, "catalog", {"status": "1"})["list"],
                         [{"shortPlayId": "1", "language": "es", "status": 1}])
        self.assertEqual(self.service.handle(LIBRARY, "status", {})["catalog"]["active"], 1)
        self.denied(409, LIBRARY, "episodes", {"shortPlayId": "2"})
        self.denied(409, LIBRARY, "materials", {"shortPlayId": "2"})
        self.denied(404, LIBRARY, "info", {"shortPlayId": "missing"})
        link = dict(APP, linkType=1, shortPlayId="2")
        self.denied(409, LIBRARY, "links", body=link)
        self.up.create_link.assert_not_called()
        self.up.episodes.return_value = [{"order": 1}]
        self.up.materials.return_value = [{"materialType": "poster"}]
        self.up.info.return_value = {"shortPlayId": "1", "nameCn": "剧名"}
        query = {"shortPlayId": "1", "language": "es"}
        self.assertEqual(self.service.handle(LIBRARY, "info", query)["nameCn"], "剧名")
        self.assertEqual(self.service.handle(LIBRARY, "episodes", query)["list"], [{"order": 1}])
        self.assertEqual(self.service.handle(LIBRARY, "materials", query)["list"], [{"materialType": "poster"}])
        self.up.episodes.assert_called_once_with("1")
        self.up.materials.assert_called_once_with("1", "es")
        self.up.create_link.return_value = RECEIPT
        self.assertEqual(self.service.handle(LIBRARY, "links", {}, dict(link, shortPlayId="1"))["state"],
                         "succeeded")

    def test_inflight_repeat_conflict_and_replay_after_restart(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(payload):
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return RECEIPT

        self.up.create_link.side_effect = blocked
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.service.handle, BOTH, "links", {}, APP)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.service.handle(BOTH, "links", {}, APP)["state"], "pending")
                self.denied(409, BOTH, "links", body=dict(APP, customExt="changed"))
            finally:
                release.set()
            receipt = first.result(timeout=5)
        self.assertEqual(receipt["state"], "succeeded")
        # Secret rotation and channel deactivation do not invalidate historical receipts.
        restarted = Service(self.root, dict(ENV, NETSHORT_CLIENT_SECRET="rotated", NETSHORT_CHANNELS=""), self.up)
        self.assertEqual(restarted.handle(BOTH, "links", {}, APP), receipt)
        for settings in (dict(ENV, NETSHORT_CLIENT_ID="different"),
                         dict(ENV, NETSHORT_BASE_URL="https://production.invalid")):
            isolated = Service(self.root, settings, self.up)
            self.assertEqual(isolated.handle(ADMIN, "links", {})["total"], 0)
        self.up.create_link.assert_called_once_with({"channelNo": "CH1", "linkType": 2})

    def test_unknown_rejected_and_interrupted_receipts_cannot_replay(self):
        self.up.create_link.side_effect = [
            ProviderError("请求超时", trace_id="check-first", unknown=True),
            ProviderError("渠道未授权", code=210402), RuntimeError("private failure"),
            KeyboardInterrupt(),  # Process exits between the durable claim and acknowledgment.
        ]
        for request, expected in (("unknown", "unknown"), ("denied", "rejected"), ("bug", "unknown")):
            # Distinct promotion parameters exercise independent downstream outcomes.
            payload = dict(APP, requestId=request, customExt=request)
            row = self.service.handle(BOTH, "links", {}, payload)
            self.assertEqual(row["state"], expected)
            self.assertNotIn("private failure", str(row))
            if request == "unknown":
                self.assertEqual(row["traceId"], "check-first")
            self.assertEqual(self.service.handle(BOTH, "links", {}, payload), row)
        with self.assertRaises(KeyboardInterrupt):
            self.service.handle(BOTH, "links", {}, APP)
        resumed = Service(self.root, ENV, self.up)
        self.assertEqual(resumed.handle(BOTH, "links", {}, APP)["state"], "unknown")
        self.assertEqual(self.up.create_link.call_count, 4)

    def test_tenant_scoped_link_reports_and_admin_totals(self):
        other = dict(RECEIPT, linkId="2", linkUrl="https://link.invalid/2")
        self.up.create_link.side_effect = [RECEIPT, other]
        self.service.handle(LIBRARY, "links", {}, dict(APP, owner="beta", subId="other"))
        self.denied(404, OTHER_TENANT, "link", {"requestId": "req1"})
        self.service.handle(OTHER_TENANT, "links", {}, APP)
        self.assertEqual(self.service.handle(BOTH, "link", {"requestId": "req1"})["linkId"], RECEIPT["linkId"])
        self.assertEqual(self.service.handle(OTHER_TENANT, "link", {"requestId": "req1"})["linkId"], "2")
        ids = (RECEIPT["linkId"], "2", None)
        self.up.orders.return_value = [dict(orderId=str(i), linkId=k, orderStatus=2, createTime=DAY)
                                       for i, k in enumerate(ids)]
        self.up.ad_summary.return_value = [dict(date=DAY, ad_revenue_dollars="4.00")]
        self.up.ad_detail.return_value = [dict(date=DAY, linkId=k, ad_revenue_dollars="1.00") for k in ids]
        self.assertEqual(self.sync("summary")["state"], "succeeded")
        for report in ("orders", "detail", "campaign"):
            self.assertEqual(self.sync(report)["count"], 3)
            self.assertEqual(self.service.handle(ADMIN, report, {})["total"], 3)
            self.assertEqual(self.service.handle(REPORT, report, {})["total"], 1)
            self.assertEqual(self.service.handle(REPORT, report, {})["list"][0]["linkId"], RECEIPT["linkId"])
            self.assertEqual(self.service.handle(REPORT, report, {"linkId": "2", "is_admin": "true"})["total"], 0)
            self.assertEqual(self.service.handle(OTHER_TENANT, report, {})["list"][0]["linkId"], "2")
        self.assertEqual(self.up.ad_detail.call_args_list, [call(DAY, DAY, campaign=False),
                                                           call(DAY, DAY, campaign=True)])
        status = self.service.handle(REPORT, "status", {})
        self.assertNotIn("summary", status["sync"])
        self.assertNotIn("count", status["sync"]["orders"])
        self.assertEqual(self.service.handle(LIBRARY, "status", {})["sync"], {})

    def test_midstream_failure_does_not_replace_snapshot_or_leak_trace(self):
        self.up.catalog.side_effect = [[{"shortPlayId": "1"}], []]
        previous = self.sync("catalog")

        def broken():
            yield {"shortPlayId": "2"}
            raise ProviderError("限流", code=429, trace_id="admin-only", retry_after=15)

        self.up.catalog.side_effect = [broken()]
        state = self.sync("catalog")
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["lastSuccessAt"], previous["lastSuccessAt"])
        self.assertEqual(state["traceId"], "admin-only")
        self.assertEqual(state["retryAfter"], 15)
        self.assertNotIn("traceId", self.service.handle(LIBRARY, "status", {})["sync"]["catalog"])
        self.assertEqual(self.service.handle(LIBRARY, "catalog", {})["list"][0]["shortPlayId"], "1")
        self.up.ad_summary.return_value = [dict(date=DAY, ad_revenue_dollars="5.00")]
        self.assertEqual(self.sync("summary")["state"], "succeeded")
        self.up.ad_summary.side_effect = ProviderError("未授权", code=240003)
        self.assertEqual(self.sync("summary")["state"], "failed")
        self.assertEqual(self.service.handle(ADMIN, "summary", {})["list"][0]["ad_revenue_dollars"], "5.00")

    def test_dates_and_pagination_checked_before_upstream(self):
        for kind, start, end in (("orders", DAY, "2027-01-01"), ("detail", DAY, "2026-12-31"),
                                 ("summary", DAY, "2026-11-30"), ("campaign", DAY, ""),
                                 ("orders", "2026-02-29", DAY), ("invalid", DAY, DAY)):
            self.denied(400, ADMIN, "sync", body=dict(kind=kind, start=start, end=end))
        for query in ({"start": "bad-day"}, {"page": "0"}, {"size": "101"}, {"page": "bad"}):
            self.denied(400, REPORT, "orders", query)
        self.assertEqual(self.up.mock_calls, [])
        self.up.orders.return_value = []
        self.up.ad_detail.return_value = []
        self.assertEqual(self.sync("orders", DAY, "2026-12-31")["state"], "succeeded")
        self.assertEqual(self.sync("detail", DAY, "2026-12-30")["state"], "succeeded")


if __name__ == "__main__":
    unittest.main()
