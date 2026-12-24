"""Offline protocol fixtures for NetShort CPS OpenAPI v4.5."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from features.netshort.provider import Provider, ProviderError, normalize_link


ORIGIN = "https://provider.invalid"
BASE = ORIGIN + "/cps/open/v1"
DAY = "2026-12-11"
BIG = 2101105346099310600
LINK = {"linkType": 1, "shortPlayId": "55", "channelNo": "CH-1"}


def reply(data=None, code=200, status=200, **headers):
    content = json.dumps({"code": code, "traceId": "t.2026-123", "data": data, "msg": "private content"})
    return SimpleNamespace(content=content.encode(), status_code=status, headers=headers)


def token(value="opaque"):
    return reply({"accessToken": value, "tokenType": "Bearer", "expiresIn": 600})


def page(*rows, more=False, last_id=None):
    return reply({"list": rows, "hasMore": more, "lastId": last_id})


class ProtocolTests(unittest.TestCase):
    def client(self, *responses, base=ORIGIN):
        self.http = Mock()
        self.http.request.side_effect = responses
        return Provider(base, "client-id", "client-secret", http=self.http, interval=0)

    def test_form_and_reads_and_projection(self):
        client = self.client(
            token(),
            page({"shortPlayId": 55, "businessId": BIG, "free_chapter_count": 2,
                  "name_cn": "试", "secret": "hidden"}, more=True, last_id=BIG),
            page({"shortPlayId": "56"}),
            reply({"shortPlayId": "55", "nameCn": "试", "chapterList": [{"chapterNumber": 1,
                    "chapterCover": "https://img.invalid/ok", "unknown": 10}]}),
            reply([{"order": 1, "url": "https://video.invalid/abc", "video_id": BIG}]),
            reply({"list": [{"shortPlayId": 55, "materialType": "poster", "materialUrl": "javascript:test"}]}),
            base=BASE + "/",
        )
        catalog = list(client.catalog(status=0))
        self.assertEqual(catalog[0], {"shortPlayId": "55", "businessId": str(BIG),
                                     "free_chapter_count": 2, "name_cn": "试"})
        self.assertEqual(client.info(55)["chapterList"], [
            {"chapterNumber": 1, "chapterCover": "https://img.invalid/ok"}])
        self.assertEqual(client.episodes("55")[0]["video_id"], str(BIG))
        self.assertIsNone(client.materials("55")[0]["materialUrl"])
        auth, first, nxt, info, episodes, assets = self.http.request.call_args_list
        self.assertEqual(auth.args, ("POST", BASE + "/oauth2/token"))
        self.assertEqual(auth.kwargs["data"], {"grant_type": "client_credentials",
                                             "client_id": "client-id", "client_secret": "client-secret"})
        for call in (first, nxt, info, episodes, assets):
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["headers"], {"Authorization": "Bearer opaque"})
        self.assertEqual(first.args, ("GET", BASE + "/shortPlay/list"))
        self.assertEqual(first.kwargs["params"], {"status": 0, "page": 1, "pageSize": 100, "language": "all"})
        self.assertEqual(nxt.kwargs["params"]["lastId"], str(BIG))
        self.assertEqual(info.args, ("GET", BASE + "/shortPlay/info"))
        self.assertEqual(episodes.args, ("GET", BASE + "/shortPlay/playUrl"))
        self.assertEqual(assets.args, ("POST", BASE + "/material/list"))
        self.assertEqual(assets.kwargs["json"], {"shortPlayId": "55", "language": "all"})

    def test_order_cursor_and_revenue_precision(self):
        ad = reply()
        ad.content = (b'{"code":200,"data":{"list":[{"date":"2026-12-11","linkId":2101105346099310600,'
                      b'"ad_revenue_dollars":9007199254740993.10,"campaign":"test"}],"hasMore":false}}')
        client = self.client(
            token(),
            page({"orderId": BIG, "linkId": BIG, "orderAmount": "99.00", "amount": None,
                  "afterFeeAmount": "", "createTime": "2026-12-10 22:00:00", "orderStatus": 2},
                 more=True, last_id=str(BIG)),
            page({"orderId": "42", "orderStatus": 3, "amount": 0}),
            page({"date": DAY, "ad_revenue_dollars": None}),
            page({"date": "2026-12-10", "ad_revenue_dollars": 1}, more=True, last_id="2026-12-10"),
            ad,
        )
        first, second = list(client.orders(DAY, DAY))
        self.assertEqual(first["orderId"], str(BIG))
        self.assertEqual(first["linkId"], str(BIG))
        self.assertEqual(first["createTime"], "2026-12-10 22:00:00")
        self.assertEqual(first["orderAmount"], "99.00")
        self.assertIsNone(first["amount"])
        self.assertIsNone(first["afterFeeAmount"])
        self.assertEqual(second["amount"], "0")
        self.assertIsNone(list(client.ad_summary(DAY, DAY))[0]["ad_revenue_dollars"])
        detail = list(client.ad_detail("2026-12-10", DAY, campaign=True))
        self.assertEqual(detail[-1]["ad_revenue_dollars"], "9007199254740993.10")
        self.assertEqual(detail[-1]["linkId"], str(BIG))
        _, orders, order2, summary, details, detail2 = self.http.request.call_args_list
        self.assertEqual(orders.args, ("POST", BASE + "/order/list"))
        self.assertEqual(order2.kwargs["json"]["lastId"], BIG)
        self.assertEqual(summary.args, ("POST", BASE + "/order/adSummary"))
        self.assertEqual(details.args, ("POST", BASE + "/order/adDetail"))
        self.assertIs(details.kwargs["json"]["campaign"], True)
        self.assertEqual(detail2.kwargs["json"]["lastId"], "2026-12-10")

    def test_no_truncated_pagination(self):
        row = {"orderId": 20}
        for child in (reply({"list": []}), page(), page(more=True, last_id=21), page(row, more=True),
                      page(row, more=True, last_id=20), page(row, more=True, last_id=2**63)):
            c = self.client(token(), page(row, more=True, last_id=20), child)
            with self.assertRaises(ProviderError):
                list(c.orders(DAY, DAY))
            self.assertEqual(self.http.request.call_count, 3)
        c = self.client(token(), page({"date": DAY}, more=True, last_id="2000-12-10"))
        with self.assertRaises(ProviderError):
            list(c.ad_detail(DAY, DAY))

    def test_expiry_and_read_only_refresh(self):
        c = self.client(token(), page(), token("new"), reply(code=401), token("last"), page())
        with patch("features.netshort.provider.time.monotonic", return_value=100.0):
            list(c.catalog())
        with patch("features.netshort.provider.time.monotonic", return_value=651.0):
            list(c.catalog())
        self.assertEqual(self.http.request.call_args.kwargs["headers"]["Authorization"], "Bearer last")

    def test_rate_limit_endpoint_only_and_business_codes(self):
        c = self.client(token(), reply(status=429, **{"Retry-After": "14"}), reply(code=240002))
        for _ in range(2):
            with self.assertRaises(ProviderError) as caught:
                list(c.orders(DAY, DAY))
            self.assertEqual(caught.exception.retry_after, 14)
            self.assertEqual(caught.exception.code, 429)
        with self.assertRaises(ProviderError) as caught:
            list(c.ad_summary(DAY, DAY))
        self.assertEqual(caught.exception.code, 240002)
        self.assertEqual(caught.exception.trace_id, "t.2026-123")
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(self.http.request.call_count, 3)

    def test_creation_never_replayed(self):
        for outcome, unknown in [
            (reply(code=210406), False), (reply(code=401), False), (reply(status=429), False),
            (reply(code=503), True), (reply(status=502), True), (reply(status=302), True),
            (requests.Timeout("private secret"), True), (reply({"linkId": BIG}), True),
            (reply({"linkUrl": "https://link.invalid"}), True),
            (SimpleNamespace(status_code=200, content=b"private failure"), True),
        ]:
            c = self.client(token(), outcome)
            with self.assertRaises(ProviderError) as caught:
                c.create_link(LINK)
            self.assertEqual(caught.exception.unknown, unknown)
            self.assertNotIn("private", str(caught.exception))
            self.assertEqual(self.http.request.call_count, 2)
        c = self.client(requests.Timeout("private"))
        with self.assertRaises(ProviderError) as caught:
            c.create_link(LINK)
        self.assertFalse(caught.exception.unknown)
        self.assertEqual(self.http.request.call_count, 1)

    def test_links_and_input_limits(self):
        c = self.client(token(), reply({"linkId": BIG, "linkUrl": "https://link.invalid",
                                        "expandLinkUrl": "https://view.invalid", "extra": 10}))
        result = c.create_link(dict(LINK, linkType=2, customExt="task-1", subId="channel_2", secret="no"))
        self.assertEqual(result, {"linkId": str(BIG), "linkUrl": "https://link.invalid",
                                  "expandLinkUrl": "https://view.invalid", "traceId": "t.2026-123"})
        call = self.http.request.call_args
        self.assertEqual(call.args, ("POST", BASE + "/monitorLink/create"))
        self.assertEqual(call.kwargs["json"], {"channelNo": "CH-1", "linkType": 2,
                                               "subId": "channel_2", "customExt": "task-1"})
        for change in ({"channelNo": ""}, {"shortPlayId": None}, {"subId": "a#b"},
                       {"campaignExt": "legacy"}, {"subChannel": "a&c"}, {"customExt": "c" * 129}):
            with self.assertRaises(ProviderError):
                normalize_link(dict(LINK, **change))
        for f, s, e in [(c.ad_summary, "2026-01-01", "2026-01-31"), (c.orders, "2026-01-01", "2026-02-01"),
                        (c.ad_detail, "2026-02-29", DAY), (c.orders, DAY, "2026-01-01")]:
            with self.assertRaises(ProviderError):
                list(f(s, e))
        self.assertEqual(self.http.request.call_count, 2)

    def test_bad_credentials_not_transmitted(self):
        for base in ("http://provider.invalid", "https://foo@provider.invalid", "", ORIGIN + "?param=x"):
            c = self.client(base=base)
            with self.assertRaises(ProviderError):
                list(c.catalog())
            self.http.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
