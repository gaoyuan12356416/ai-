from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from features.netshort.store import Store


DAY, NEXT = "2026-11-30", "2026-12-01"
LARGE = 2101105346099310600
REQUEST = dict(channelNo="CH-1", shortPlayId="012", linkType=1, subId="acct-17",
               subChannel="social", customExt="abc%_")


def incomplete(first):
    yield first
    raise RuntimeError("upstream interrupted")


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "db.sqlite3"
        self.store = Store(self.path)

    def link(self, owner, link, req="p1"):
        self.store.begin_link(owner, req, REQUEST)
        return self.store.finish_link(owner, req, "succeeded",
                                      {"linkId": link, "linkUrl": "https://example.com/",
                                       "ignored": "private"})

    def test_atomic_catalog_and_search(self):
        s = self.store
        active = dict(shortPlayId="012", shortPlayLibraryRemark="SH-10", shortPlayName="Straße",
                      name_cn="新剧", businessId=LARGE, language="en_US", status=1)
        other = dict(active, status=0, language="de_DE")
        s.replace_catalog([other, active, dict(active)])
        self.assertEqual(s.catalog_stats(), dict(active=1, total=2, languages=["de_DE", "en_US"]))
        self.assertEqual(s.get_story("012")["language"], "en_US")
        self.assertEqual(s.get_story("012")["businessId"], str(LARGE))
        self.assertIsNone(s.get_story("12"))
        for query in ("新剧", "012", "Strasse", "sh-10", str(LARGE)):
            self.assertEqual(s.list_rows("catalog", q=query, size=1, page=2)["list"][0]["status"], 0)
        self.assertEqual(s.list_rows("catalog", status=0, language="en_US")["total"], 0)
        with self.assertRaises(ValueError):
            s.replace_catalog([active, dict(active, status=0)])
        with self.assertRaises(RuntimeError):
            s.replace_catalog(incomplete(dict(active, shortPlayId="200")))
        self.assertEqual(s.catalog_stats()["total"], 2)
        s.replace_catalog([dict(active, status=0)])
        self.assertEqual(s.get_story("012")["status"], 0)
        self.assertEqual(s.catalog_stats()["total"], 1)

    def test_concurrent_link_claim_receipt_and_unknown(self):
        s = self.store
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(lambda _: s.begin_link("one", "same", REQUEST)[0], range(12)))
        self.assertEqual(claims.count(True), 1)
        self.assertFalse(Store(self.path).begin_link("one", "same", REQUEST)[0])
        with self.assertRaises(ValueError):
            s.begin_link("one", "same", dict(REQUEST, shortPlayId="another"))
        receipt = s.finish_link("one", "same", "unknown", error="timeout", trace_id="T")
        self.assertEqual(Store(self.path).begin_link("one", "same", REQUEST), (False, receipt))
        self.assertEqual(receipt["traceId"], "T")
        self.assertIsNone(s.get_link("two", "same"))
        success = self.link("two", LARGE, "same")
        self.assertNotIn("ignored", success)
        self.assertNotIn("owner", success)
        self.assertEqual(success["linkId"], str(LARGE))
        self.assertEqual(s.finish_link("two", "same", "rejected"), success)
        for q in ("012", "ACCT-17", "abc%_", "ch-1", "SOCIAL", str(LARGE)):
            self.assertEqual(s.list_rows("links", "two", q=q)["list"], [success])
        self.assertEqual(s.list_rows("links", "one", link_id=str(LARGE))["list"], [])
        self.assertEqual(s.list_rows("links")["total"], 2)
        with self.assertRaises(ValueError):
            s.finish_link("one", "missing", "rejected")

    def test_link_only_attribution_and_cross_owner_conflict(self):
        s = self.store
        self.link("one", LARGE)
        self.link("one", LARGE, "also-one")
        self.link("two", "123")
        links = [LARGE, "123", None, "unknown"]
        ads = [dict(date=DAY, linkId=k, ad_revenue_dollars="0.01") for k in links]
        orders = [dict(linkId=k, orderId=i, theaterId="012", campaign="abc%_")
                  for i, k in enumerate(links, 1)]
        s.replace_report("summary", DAY, DAY, [dict(date=DAY, ad_revenue_dollars="0.04")])
        s.replace_report("orders", DAY, DAY, orders)
        s.replace_report("detail", DAY, DAY, ads)
        s.replace_report("campaign", DAY, DAY, [dict(r, campaign="abc%_") for r in ads])
        self.assertEqual(s.list_rows("summary", "one")["total"], 0)
        for kind in ("orders", "detail", "campaign"):
            self.assertEqual(s.list_rows(kind)["total"], 4)
            self.assertEqual(s.list_rows(kind, "one")["total"], 1)
            self.assertEqual(s.list_rows(kind, "one", link_id="123")["total"], 0)
            self.assertEqual(s.list_rows(kind, "two")["list"][0]["linkId"], "123")
        self.link("two", LARGE, "reused")
        for kind in ("orders", "detail", "campaign"):
            for owner in ("one", "two"):
                self.assertEqual(s.list_rows(kind, owner, link_id=str(LARGE))["total"], 0)
            self.assertEqual(s.list_rows(kind, link_id=str(LARGE))["total"], 1)
        with self.assertRaises(ValueError):
            s.list_rows("detail", "")
        self.assertEqual(s.list_rows("orders", "one", q="' OR 1=1 --")["total"], 0)

    def test_crash_recovery_and_verified_receipt_only(self):
        s = self.store
        self.link("ok", "4")
        s.begin_link("one", "r", REQUEST)
        s.begin_link("two", "r", REQUEST)
        failed = s.finish_link("two", "r", "unknown", error="timeout", trace_id="t1")
        proof = "provider-ticket-007"
        result = dict(linkId=LARGE, linkUrl="https://example.com/", evidence="not public")
        with self.assertRaises(ValueError):
            s.resolve_link("one", "r", result, evidence=proof)
        s = Store(self.path)
        self.assertEqual(s.mark_interrupted(), 1)
        self.assertEqual(s.mark_interrupted(), 0)
        self.assertEqual(s.get_link("ok", "p1")["state"], "succeeded")
        self.assertEqual(s.get_link("one", "r")["state"], "unknown")
        self.assertFalse(s.begin_link("one", "r", REQUEST)[0])
        self.assertEqual(s.get_link("two", "r"), failed)
        self.assertEqual(s.finish_link("two", "r", "succeeded", result), failed)
        for invalid in ("", " ", "x"*129, "a\nb"):
            with self.assertRaises(ValueError):
                s.resolve_link("two", "r", result, evidence=invalid)
        with self.assertRaises(ValueError):
            s.resolve_link("two", "r", {"linkId": LARGE}, evidence=proof)
        self.assertEqual(s.get_link("two", "r"), failed)
        fixed = s.resolve_link("two", "r", result, evidence=proof)
        self.assertEqual((fixed["state"], fixed["traceId"], fixed["error"]), ("succeeded", "t1", ""))
        self.assertEqual(s.begin_link("two", "r", REQUEST), (False, fixed))
        self.assertNotIn("evidence", fixed)
        self.assertNotIn(proof, json.dumps(s.list_rows("links")))
        self.assertEqual(s.get_link("one", "r")["state"], "unknown")
        with self.assertRaises(ValueError):
            s.resolve_link("two", "r", dict(result, linkId="changed"), evidence="new")
        db = sqlite3.connect(self.path)
        try:
            audit = db.execute("SELECT evidence, previous_data FROM link_reconciliations").fetchall()
        finally:
            db.close()
        self.assertEqual(len(audit), 1)
        self.assertEqual((audit[0][0], json.loads(audit[0][1])), (proof, failed))

    def test_order_upsert_keeps_other_orders_and_matches_creation_time(self):
        s = self.store
        first = dict(orderId=LARGE, linkId=LARGE, createTime=DAY+" 12:00:00",
                     orderStatus=2, orderAmount="3.00", afterFeeAmount=None, amount="")
        s.replace_report("orders", NEXT, NEXT, [first, dict(orderId="02")])
        self.assertEqual(s.list_rows("orders", start=NEXT)["total"], 0)
        self.assertEqual(s.list_rows("orders", end=DAY)["total"], 1)
        refund = dict(first, orderStatus=3, refundTime=NEXT)
        s.replace_report("orders", NEXT, NEXT, [refund])
        s.replace_report("orders", DAY, DAY, [])
        self.assertEqual(s.list_rows("orders")["total"], 2)
        self.assertEqual(s.list_rows("orders", status="2")["total"], 0)
        self.assertEqual(s.list_rows("orders", q=str(LARGE), status=3)["list"],
                         [dict(refund, orderId=str(LARGE), linkId=str(LARGE))])
        with self.assertRaises(RuntimeError):
            s.replace_report("orders", NEXT, NEXT, incomplete(first))
        self.assertEqual(s.list_rows("orders", status="3")["total"], 1)

    def test_cli_resolves_exact_original_without_touching_pending_or_disclosing_proof(self):
        owner = json.dumps(["tenant", "123"], separators=(",", ":"))
        s = self.store
        s.begin_link(owner, "interrupted", REQUEST)
        s.finish_link(owner, "interrupted", "unknown")
        s.begin_link(owner, "other-request", REQUEST)
        record = dict(tenantKey="tenant", userId=123, requestId="interrupted", evidence="ticket-42",
                      result={"linkId": LARGE, "linkUrl": "https://example.com/receipt"})
        for body, expected in [
                (dict(record, tenantKey="other"), "not_applied"),
                (dict(record, payload=dict(REQUEST, shortPlayId="99")), "not_applied"),
                (dict(record, result={"linkId": "5", "linkUrl": "javascript:void(0)"}), "not_applied"),
                (record, "succeeded")]:
            proc = subprocess.run([sys.executable, "-B", "-m", "features.netshort.reconcile",
                                   str(self.path)], cwd=Path(__file__).resolve().parents[1],
                                  input=json.dumps(body), capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, int(expected != "succeeded"))
            self.assertEqual(proc.stderr, "")
            self.assertEqual(json.loads(proc.stdout), {"state": expected})
        self.assertEqual(s.get_link(owner, "interrupted")["linkId"], str(LARGE))
        self.assertEqual(s.get_link(owner, "other-request")["state"], "pending")

    def test_ads_ranges_are_complete_and_independent(self):
        s = self.store
        first = dict(date=DAY, linkId=LARGE, ad_revenue_dollars=Decimal("0.30"))
        s.replace_report("detail", DAY, NEXT, [first, dict(first, date=NEXT)])
        s.replace_report("summary", DAY, DAY, [dict(date=DAY, ad_revenue_dollars=None)])
        s.replace_report("campaign", DAY, DAY, [dict(first, campaign=c) for c in ("a", "b")])
        with self.assertRaises(ValueError):
            s.replace_report("detail", NEXT, NEXT, [first])
        with self.assertRaises(ValueError):
            s.replace_report("detail", DAY, NEXT, [first, dict(first, ad_revenue_dollars="0.35")])
        with self.assertRaises(RuntimeError):
            s.replace_report("detail", DAY, NEXT, incomplete(first))
        self.assertEqual(s.list_rows("detail")["total"], 2)
        s.replace_report("detail", NEXT, NEXT, [])
        self.assertEqual(s.list_rows("detail")["list"],
                         [dict(first, linkId=str(LARGE), ad_revenue_dollars="0.30")])
        self.assertIsNone(s.list_rows("summary")["list"][0]["ad_revenue_dollars"])
        self.assertEqual(s.list_rows("campaign", q="b")["total"], 1)
        self.assertEqual(s.list_rows("campaign")["total"], 2)


if __name__ == "__main__":
    unittest.main()
