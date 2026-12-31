"""No live upstream, Playwright, secrets or clock sleeps required."""
import csv
import io
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch

from features.netshort.store import Store
from features.netshort.toplists import BOARDS, SITE, ChartError, HttpFailure, parse, read_public, refresh_due


NOW = datetime(2026, 12, 31, 0, 16, tzinfo=timezone.utc)
A, B, C = ("2137811716128944130", "2137834733445894145", "2137812034250129410")
ROBOTS = "User-agent: *\nAllow: /\nDisallow: /prod-web-api/\n"


def chart(board, ids=(A, B, C), total=None):
    entries = [{"position": i, "item": {"name": "Same title", "url": SITE+"/full-episodes/game-"+sid}}
               for i, sid in enumerate(ids, 1)]
    data = {"@graph": [{"@type": "BreadcrumbList"}, {"@type": "ItemList",
            "@id": SITE+BOARDS[board]+"#itemlist", "numberOfItems": len(entries) if total is None else total,
            "itemListElement": entries[::-1]}]}
    return '<script type="application/ld+json">'+json.dumps(data)+'</script>'


class ToplistsTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = Store(Path(d.name)/"test.db")
        self.stop = threading.Event()
        self.stop.wait = Mock(return_value=False)
        self.pages = {"/robots.txt": ROBOTS, **{path: chart(key) for key, path in BOARDS.items()}}
        self.pages[BOARDS["recommended"]] = chart("recommended", (C, A))
        self.fetch = Mock(side_effect=lambda path: self.pages[path])

    def run_sync(self, clock=NOW, proxy=""):
        refresh_due(self.store, self.stop, now=clock, fetch=self.fetch, proxy=proxy)

    def test_jsonld_identity_completeness_and_exact_ids(self):
        self.assertEqual([x["id"] for x in parse("new", chart("new"))], [A, B, C])
        for text in [chart("trending"), "<html>challenge</html>", chart("new", (A, A)),
                     chart("new", total=4), chart("new", ()), chart("new").replace("full-episodes", "fake"),
                     chart("new").replace('"position": 2', '"position": 5')]:
            with self.subTest(text=text[:35]), self.assertRaises(ChartError):
                parse("new", text)

    def test_english_id_only_original_order_and_late_catalog(self):
        self.run_sync()
        rows = [dict(shortPlayId=sid, status=1, shortPlayName="Same title", language="en_US",
                     shortPlayLibraryRemark=code, tags=["One"]) for sid, code in ((C, "c"), (A, "a"), ("42", "x"))]
        rows.append(dict(rows[1], language="de_DE"))
        self.store.replace_catalog(rows)
        def catalog(**options):
            return self.store.list_rows("catalog", board="trending", **options)
        page = catalog(size=1, page=2, tag="one", q="title", status="1")
        self.assertEqual((page["total"],page["list"][0]["shortPlayId"]), (2,C))
        self.assertEqual(page["list"][0]["toplistRanks"], {"trending":3, "recommended":1, "new":3})
        self.assertEqual(page["boards"]["trending"]["missing"][0]["id"], B)
        self.assertEqual(catalog(language="de_DE")["total"],0)
        self.assertEqual(catalog(output="ids")["ids"], [A,C])
        self.assertEqual(catalog(output="codes")["ids"], ["a","c"])
        data = b"".join(catalog(output="csv").chunks).decode("utf-8-sig")
        exported = list(csv.DictReader(io.StringIO(data)))
        self.assertEqual([r["官网趋势榜名次"] for r in exported], ["1","3"])
        self.assertEqual(exported[0]["短剧 ID"], "'"+A)
        self.assertEqual(self.store.list_rows("catalog", language="de_DE")["list"][0].get("toplistRanks"), None)
        rows.append(dict(rows[0],shortPlayId=B,status=0))
        self.store.replace_catalog(rows)
        self.assertEqual(catalog(status=0)["list"][0]["shortPlayId"], B)
        self.assertEqual(catalog()["boards"]["trending"]["active"], 2)
        rows[-1]["status"]=1
        self.store.replace_catalog(rows)
        self.assertEqual(catalog(status=1, output="ids")["ids"], [A,B,C])
        self.assertFalse(catalog()["boards"]["trending"]["missing"])

    def test_daily_restart_and_failure_isolation(self):
        self.run_sync()
        self.assertEqual(self.stop.wait.call_args_list, [call(30)]*3)
        tomorrow = NOW+timedelta(days=1)
        self.store = Store(self.store.path)
        self.fetch.reset_mock()
        self.run_sync(tomorrow-timedelta(minutes=17))
        self.fetch.assert_not_called()
        def fetch(path):
            if path == BOARDS["trending"]:
                raise HttpFailure(403)
            return self.pages[path]
        self.pages[BOARDS["new"]] = "<html>challenge</html>"
        self.fetch.side_effect = fetch
        self.run_sync(tomorrow)
        boards = self.store.list_rows("catalog")["boards"]
        self.assertEqual(boards["trending"]["total"],3)
        self.assertIn("403",boards["trending"]["error"])
        self.assertTrue(boards["new"]["error"])
        self.assertTrue(boards["new"]["lastSuccessAt"].startswith("2026-12-31"))
        self.assertTrue(boards["recommended"]["lastSuccessAt"].startswith("2027-01-01"))
        self.fetch.reset_mock()
        self.pages[BOARDS["new"]] = chart("new", (B,))
        self.run_sync(tomorrow+timedelta(hours=12))
        self.fetch.assert_not_called()
        self.fetch.side_effect = lambda path: self.pages[path]
        self.run_sync(tomorrow+timedelta(days=1))
        self.assertEqual(self.fetch.call_count,4)
        boards = self.store.list_rows("catalog")["boards"]
        self.assertFalse(boards["trending"]["error"])
        self.assertEqual(boards["new"]["total"],1)

    def test_403_one_fallback_only_and_no_proxy_for_ordinary_requests(self):
        backup = "http://test.invalid:8080"
        def fetch(path, *, proxy=""):
            if path!="/robots.txt" and not proxy:
                raise HttpFailure(403)
            return self.pages[path]
        self.fetch.side_effect=fetch
        self.run_sync(proxy=backup)
        self.assertEqual(self.fetch.call_args_list, [
            call("/robots.txt"), call(BOARDS["trending"]), call(BOARDS["trending"],proxy=backup),
            call(BOARDS["recommended"]), call(BOARDS["new"])])
        self.assertEqual(self.stop.wait.call_args_list, [call(30),call(60),call(30),call(30)])
        self.assertEqual(self.store.list_rows("catalog")["boards"]["trending"]["total"],3)
        self.run_sync(NOW+timedelta(hours=6), proxy=backup)
        self.assertEqual(self.fetch.call_count,5)

    def test_challenge_and_throttle_pause_without_retry(self):
        self.fetch.side_effect=[ROBOTS, HttpFailure(429,"100000")]
        self.run_sync(proxy="http://test.invalid:8080")
        self.run_sync(NOW+timedelta(days=1))
        self.assertEqual(self.fetch.call_count,2)
        self.fetch.side_effect=[ROBOTS, HttpFailure(403, challenge=True)]
        self.run_sync(NOW+timedelta(days=2), proxy="http://test.invalid:8080")
        self.assertEqual(self.fetch.call_count,4)

    @patch("features.netshort.toplists.http.client.HTTPSConnection")
    def test_fixed_https_destination(self, connect):
        response = connect.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"body"
        response.headers.get_content_type.return_value = "text/html"
        self.assertEqual(read_public(BOARDS["new"],proxy="http://test.invalid:8080"),"body")
        connect.assert_called_once_with("test.invalid",8080,timeout=12)
        connect.return_value.set_tunnel.assert_called_once_with("netshort.com",443)
        self.assertEqual(set(connect.return_value.request.call_args.kwargs["headers"]),{"User-Agent","Accept-Language"})
        with self.assertRaises(ChartError):
            read_public(BOARDS["new"],proxy="http://admin@example.org:8888")

    def test_disallow_and_stop(self):
        self.pages["/robots.txt"]="User-agent: *\nDisallow: /toplist/"
        self.run_sync()
        self.fetch.assert_called_once_with("/robots.txt")
        for chart_info in self.store.list_rows("catalog")["boards"].values():
            self.assertIn("规则", chart_info["error"])
            self.assertFalse(chart_info["lastSuccessAt"])
        self.stop.set()
        self.fetch.reset_mock()
        self.run_sync(NOW+timedelta(days=1))
        self.fetch.assert_not_called()
