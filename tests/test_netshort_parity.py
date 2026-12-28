"""NetShort official catalogue, self-service links, media and report boundaries."""
import csv
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from features.netshort.service import Service, Problem
from features.netshort.provider import Provider, ProviderError

USER = dict(tenant_key="one", user_id="u", name="Alice",
            permissions=dict(netshort_library=True, netshort_report=True))
OTHER = dict(USER, tenant_key="two", name="Bob")
ADMIN = dict(USER, user_id="a", name="Admin", is_admin=True)
DAY = "2026-12-01"
SID = "1808055875428081665"
LINK = "2137466588868120578"
RANGE = dict(start=DAY, end=DAY)
BODY = dict(requestId="one", shortPlayId=SID, channelNo="CH1", linkType=1, subChannel="fb")
RESULT = dict(linkId=LINK, linkUrl="https://example.org/a")


class ParityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.up = Mock(spec=Provider)
        self.up.create_link.return_value = RESULT
        self.service = Service(tmp.name, dict(NETSHORT_BASE_URL="https://provider.test", NETSHORT_CLIENT_ID="x",
                                              NETSHORT_CLIENT_SECRET="test", NETSHORT_CHANNELS="CH1"), self.up)
        self.call = self.service.handle
        self.db = self.service.store
        now = datetime.now(timezone(timedelta(hours=8)))
        self.story = dict(shortPlayId=SID, language="en_US", shortPlayName="=My Story",
                          shortPlayLibraryRemark="N003", tags=["Modern Romance"], status=1,
                          publiced_at=(now-timedelta(hours=4)).strftime("%Y-%m-%d %H:%M:%S"))
        self.db.replace_catalog([dict(self.story, shortPlayId="10", language="fr_FR", publiced_at=DAY+" 00:00:00"),
                                 self.story, dict(self.story, shortPlayId="12", status=0)])

    def test_filtered_catalog_ids_and_csv(self):
        q = dict(recent="24", status="1", tag="romance", output="ids")
        self.assertEqual(self.call(USER, "catalog", q)["ids"], [SID])
        codes = self.call(USER, "catalog", dict(output="codes", code="N003", size=1))
        self.assertEqual(codes["ids"], ["N003"])
        self.assertEqual(self.call(USER, "catalog", {"status":"1","code":"N003"})["list"][0]["shortPlayId"], SID)
        r = self.call(USER, "catalog", {"output":"csv", "status":"1", "size":1})
        rows = list(csv.reader(io.StringIO(b"".join(r.chunks).decode("utf-8-sig"))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][:3], ["'"+SID, "N003", "'=My Story"])
        with self.assertRaises(Problem):
            self.call(dict(USER,permissions=dict(netshort_report=True)), "catalog", {"output":"csv"})

    def test_owner_link_reuse_and_changed_variants(self):
        self.call(USER, "links", {}, dict(BODY, createdBy="spoof"))
        existing = self.call(USER,"links",{},dict(BODY,requestId="two"))
        self.assertTrue(existing["reused"])
        self.assertEqual(existing["createdBy"], "Alice")
        self.assertEqual(existing["requestId"], "one")
        self.up.create_link.assert_called_once()
        self.assertEqual(self.call(USER,"catalog",{"q":SID})["list"][0]["myLinks"],1)
        self.assertNotIn("myLinks", self.call(ADMIN,"catalog",{"q":SID})["list"][0])
        self.assertEqual(self.call(ADMIN,"links",{"mine":"1","storyId":SID})["total"],0)
        self.call(OTHER,"links",{},BODY)
        self.call(USER,"links",{},dict(BODY,requestId="v",customExt="test"))
        self.assertEqual(self.up.create_link.call_count,3)
        self.assertEqual(self.call(USER,"links",{"storyId":SID})["total"],2)

    def test_unknown_never_resent_with_fresh_id(self):
        self.up.create_link.side_effect = ProviderError("unknown", unknown=True)
        self.call(USER, "links", {}, BODY)
        next_row = self.call(USER, "links", {}, dict(BODY,requestId="different"))
        self.assertEqual((next_row["state"], next_row["requestId"]), ("unknown","one"))
        self.up.create_link.assert_called_once()

    def test_effects_precision_permissions_refund_and_no_double_count(self):
        self.call(USER, "links", {}, BODY)
        self.db.replace_report("orders",DAY,DAY,[
            dict(orderId="1",orderStatus=2,orderAmount="0.10",afterFeeAmount=None,linkId=LINK,createTime=DAY),
            dict(orderId="2",orderStatus=2,orderAmount="0.20",afterFeeAmount="0.18",linkId=LINK,createTime=DAY),
            dict(orderId="3",orderStatus=3,orderAmount="100.00",linkId=LINK,createTime=DAY,refundTime="2026-12-02 14:00:00"),
            dict(orderId="4",orderStatus=2,orderAmount="60.00",linkId="unmatched",createTime=DAY)])
        for k in ["campaign","detail","summary"]:
            self.db.replace_report(k,DAY,DAY,[dict(date=DAY,linkId=LINK,ad_revenue_dollars="1.0456")])
        q=dict(RANGE, dims="source,story,actor")
        r=self.call(USER,"effects",q)
        self.assertEqual(r["total"],1)
        row=r["list"][0]
        self.assertEqual((row["source"],row["actor"],row["paid"],row["refunded"]),("fb","Alice",2,1))
        self.assertIn(SID,row["story"])
        self.assertEqual((row["paidUsd"],row["afterFeeUsd"],row["adUsd"]),("0.30",None,"1.0456"))
        self.assertEqual(self.call(OTHER,"effects",q)["total"],0)
        self.assertEqual(self.call(ADMIN,"effects",q)["total"],2)
        self.assertEqual(self.call(USER,"orders",dict(start="2026-12-02",refund="1"))["total"],1)
        raw=self.call(OTHER,"effects",dict(q,output="csv"))
        self.assertNotIn(b"Alice",b"".join(raw.chunks))
        with self.assertRaises(Problem):
            self.call(dict(USER,permissions=dict(netshort_library=True)), "effects", q)
        self.call(OTHER,"links",{},BODY)
        self.assertEqual(self.call(USER,"effects",q)["total"],0)
        self.assertEqual(self.call(ADMIN,"effects",q)["summary"]["adUsd"],"1.0456")

    def test_rankings_and_daily_values_use_full_visible_set(self):
        self.call(USER, "links", {}, BODY)
        end = "2026-12-12"
        self.db.replace_report("orders", DAY, end, [
            dict(orderId=str(n), orderStatus=2, linkId=LINK, createTime="2026-12-%02d" % n,
                 orderAmount=str(n) + ".01", afterFeeAmount="0" if n == 1 else None)
            for n in range(1, 13)
        ] + [dict(orderId="99", orderStatus=2, linkId="other", createTime=end, orderAmount="999")])
        q = dict(start=DAY, end=end, dims="day,source", page=2, size=1)
        r = self.call(USER, "effects", q)
        self.assertEqual((len(r["list"]), len(r["trend"]), len(r["rankings"]["paidUsd"])), (1, 12, 10))
        self.assertEqual(r["trend"][0]["day"], DAY)
        self.assertEqual(r["trend"][-1]["paidUsd"], "12.01")
        self.assertEqual(r["rankings"]["paidUsd"][0], dict(labels=[end, "fb"], value="12.01"))
        self.assertEqual(r["rankings"]["afterFeeUsd"], [dict(labels=[DAY, "fb"], value="0")])
        self.assertFalse(r["rankings"]["refunded"])
        self.assertFalse(r["rankings"]["adUsd"])
        self.assertFalse(self.call(OTHER, "effects", q)["trend"])
        self.assertFalse(self.call(OTHER, "effects", q)["rankings"]["paidUsd"])
        self.assertFalse(self.call(USER, "effects", dict(q, q="missing"))["trend"])

    def test_official_material_handles(self):
        self.up.materials.return_value=[dict(materialType="video",materialUrl="https://video.netshort.com/m.mp4"),
                                        dict(materialType="cover",materialUrl="https://other.invalid/img.jpg")]
        rows=self.call(USER,"materials",{"shortPlayId":SID})["list"]
        self.assertNotIn("downloadKey",rows[1])
        query={"key":rows[0]["downloadKey"]}
        with patch("features.netshort.assets.requests.get") as fetch:
            with self.assertRaises(ProviderError):
                self.call(OTHER,"download",query)
            with self.assertRaises(ProviderError):
                self.call(USER,"download",{"key":"https://other.invalid/m"})
            fetch.assert_not_called()
            response=fetch.return_value
            response.status_code=200
            response.headers={"Content-Type":"video/mp4", "Content-Length":"3"}
            response.iter_content.return_value=iter([b"abc"])
            file=self.call(USER,"download",query)
            self.assertEqual(file.size,3)
            self.assertEqual(b"".join(file.chunks),b"abc")
            self.assertFalse(fetch.call_args.kwargs["allow_redirects"])
            file.close()
            response.status_code=302
            with self.assertRaises(ProviderError):
                self.call(USER,"download",query)
