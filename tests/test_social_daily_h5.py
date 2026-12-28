import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.social_analytics.tiktok import campaign_key
from features.social_daily_report import billing, h5_daily, h5_revenue
from features.social_daily_report.report import build_cards, require_complete
from test_social_daily_billing import DAY, baseline, bill, link


def payload(*entries):
    rows = [dict(type="campaign", cid=cid, n=1, iap=iap, iaa=iaa)
            for cid, site, iap, iaa in entries]
    control = dict(type="control", feed=99, n=len(entries), missing=0,
                   iap=sum(r["iap"] for r in rows), iaa=sum(r["iaa"] for r in rows))
    registry = {cid: dict(original="one", site=site, name="frozen", page="page", material="material")
                for cid, site, *_ in entries if site}
    return (*h5_revenue.summarize([control, *rows]), registry)


class H5DailyTests(unittest.TestCase):
    def test_historical_collision_and_unregistered_value(self):
        catalog = [link(), link("facebook", "one", "b", site="2310")]
        data = payload(("one", "2116", 1000, 30), ("unique", "2310", 1, 3), ("unknown", None, 9, 0))
        report = baseline(catalog)
        financials = billing.aggregate(catalog, [bill()], DAY, h5_payload=data)
        billing.apply(report, financials)
        require_complete(report)
        self.assertEqual(report["totals"]["revenue_cents"], 1134)
        self.assertEqual(report["totals"]["h5_cents"], 1034)
        self.assertEqual(report["totals"]["iaa_cents"], 33)
        self.assertEqual(report["totals"]["iap_cents"], 1101)
        self.assertEqual(report["totals"]["conversions"], 1)
        self.assertEqual(report["quality"]["billing"]["included"]["payment_orders"], 1)
        self.assertEqual(report["quality"]["billing"]["h5"]["unassigned_cents"], 9)
        self.assertEqual(report["shared_report"]["totals"]["revenue_cents"], 1134)
        self.assertEqual({r["owner"]: r["h5_cents"] for r in report["rows"]}, {"a": 1030, "b": 4})
        self.assertEqual(report["platforms"]["facebook"]["totals"]["h5_cents"], 4)
        report["report_date"] = "2026-12-25"
        text = json.dumps(build_cards(report, "chat"), ensure_ascii=False)
        for word in ("$10.43", "其中 H5 $10.34", "$0.09 待归属", "$11.34", "$10.30", "仅统计 App"):
            self.assertIn(word, text)

    def test_exact_name_and_original_including_tiktok_and_manual_youtube(self):
        key = campaign_key("one", "frozen")
        catalog = [link(), link("tiktok", key, "b", site="2250"),
                   link("youtube", "one", "c", manual=True, published=False)]
        data = payload(("a1", "2250", 55, 0), ("a2", "2284", 80, 2), ("a3", "2250", 7, 1))
        data[2]["a3"]["name"] = "wrong"
        result = billing.aggregate(catalog, [bill()], DAY, h5_payload=data)
        self.assertEqual(result["tt_attributed"].h5_cents, 55)
        self.assertEqual(result["sites"]["2284"].h5_cents, 82)
        self.assertEqual(result["h5"]["unassigned_cents"], 8)
        self.assertEqual(result["total"].revenue_cents, 237)

    def test_frozen_source_and_existing_owner_scope(self):
        catalog = [link(), link("facebook", "one", "b", site="2310")]
        data = payload(("fb", "2310", 120, 0), ("other", "2116", 16, 2))
        data[2]["fb"]["page"] = "someone-else"
        result = billing.aggregate(catalog, [bill()], DAY, h5_payload=data, known={("tenant", "b", "facebook")})
        self.assertEqual(result["h5"]["unassigned_cents"], 138)
        self.assertEqual(result["total"].revenue_cents, 100)
        self.assertEqual(result["h5"]["unassigned_campaigns"], 2)

    def test_public_keys_only_with_effective_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "ids.sqlite3")
            db = sqlite3.connect(path)
            db.executescript("""
            CREATE TABLE links(identity, public, site, original, name, page, material, created);
            INSERT INTO links VALUES(1,'long','2116','old','frozen','','',0),
                (2,'future','2310','old','frozen','','',4102444800),
                (3,'mobo','2250','old','frozen','','',0),(4,'no-path','2250','old','frozen','','',0);
            CREATE TABLE paths(identity);
            INSERT INTO paths VALUES(1),(1),(2),(3);
            CREATE TABLE meta(key);
            INSERT INTO meta VALUES('mobo:3');
            """)
            db.close()
            with patch.dict(os.environ, AI_PUBLIC_ID_DATABASE=path):
                rows = h5_daily.registry(DAY, ["long", "old", "future", "mobo", "no-path", "LONG"])
            self.assertEqual(list(rows), ["long"])
            self.assertEqual(rows["long"]["original"], "old")
            alias_path = path + ".ab"
            ab = sqlite3.connect(alias_path)
            ab.executescript("""
                CREATE TABLE visits(visitor TEXT, arm TEXT);
                CREATE TABLE links(visitor TEXT, alias TEXT, public TEXT, at INTEGER);
                INSERT INTO visits VALUES('1','A'),('2','B');
                INSERT INTO links VALUES('1','control','long',0),('2','web','long',0),
                ('2','later','long',4102444800),('2','other','mobo',0);
            """)
            ab.close()
            with patch.dict(os.environ, AI_PUBLIC_ID_DATABASE=path, DW_GLOBAL_AB_DB=alias_path):
                trial = h5_daily.registry(DAY, ["control", "web", "later", "other"])
                self.assertEqual(trial, {"web": rows["long"]})

    def test_no_matching_campaign_and_feed_not_ready_are_distinct(self):
        for count, state in ((1, "no_match"), (0, "pending")):
            with patch.object(h5_daily, "query_source_rows", return_value=[
                    dict(type="control", feed=count, n=0, missing=0, iap=0, iaa=0)]):
                out = h5_daily.read({}, "2026-12-25")
            self.assertEqual(out[0]["state"], state)
            self.assertEqual(out[2], {})
        with self.assertRaises(ValueError):
            h5_revenue.summarize([dict(type="control", feed=2, n=1, missing=0, iap=12, iaa=0)])
