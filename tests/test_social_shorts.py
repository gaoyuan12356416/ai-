"""One physical YouTube source, two independently selectable report channels."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from features.gpu_offload.reports import render
from features.social_analytics import report, routes, warehouse_reader, warehouse_refresh
from tests.test_social_analytics import ACTOR, catalog, metric

DAY = "2026-12-17"
SHORTS = "youtube_shorts"


def video(cid, **kwargs):
    return catalog(campaign=cid, date=DAY, publications=[
        dict(id="youtube:" + cid, date=DAY, kind="video")], **kwargs)


class ShortsReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        short = video("s", youtube_shorts=True)
        rows = [short, video("v"), dict(short, link_id="youtube:duplicate"),
                video("private", tenant="other", youtube_shorts=True),
                catalog(campaign="manual", date=DAY, link_type="manual"),
                catalog(campaign="pending", date=DAY, youtube_shorts=True)]
        facts = [metric(campaign=cid, cents=cents, date=DAY, site_id="2284", iaa_cents=10)
                 for cid, cents in [("s", 120), ("v", 340), ("manual", 50), ("private", 800)]]
        manifest = dict(version="v1", start=DAY, end=DAY, database="snapshots/v1.sqlite3",
                        generated_at=datetime.now(timezone.utc).isoformat(),
                        coverage={"youtube:2284": [DAY]}, iaa_coverage={"youtube:2284": [DAY]})
        warehouse_refresh.snapshot(self.root, "v1", dict(catalog=rows, metrics=facts, titles={}), manifest)
        (self.root / "current.json").write_text(json.dumps(manifest))
        self.app = {"SOCIAL_ANALYTICS_WAREHOUSE_ROOT": str(self.root)}
        self.query = dict(start=[DAY], end=[DAY], group_by=["date,platform"])

    def read(self, *platforms, actor=ACTOR, **extra):
        return warehouse_reader.build_report(self.app, actor, dict(self.query, platform=list(platforms), **extra))

    def test_split_totals_same_account_permissions_and_csv(self):
        costs = {"version": "test", "records": {"youtube:s": {"api_microusd": 90000, "traffic_bytes": 0}}}
        with patch.object(report.publishing_costs, "snapshot", return_value=costs):
            both = self.read("youtube", SHORTS)
            shorts = self.read(SHORTS, channel=["youtube:account"])
            videos = self.read("youtube")
            all_channels = self.read()
        self.assertEqual(len(both["rows"]), 2)
        self.assertEqual(both["totals"]["revenue_cents"], 510)
        self.assertEqual(all_channels["totals"]["published_count"], 2)
        self.assertEqual(all_channels["platform_totals"][SHORTS], both["platform_totals"][SHORTS])
        for field in (*report.FIELDS, "iaa_cents", "links", "published_count", "cost_microusd"):
            self.assertEqual(both["totals"][field], shorts["totals"][field] + videos["totals"][field], field)
        self.assertEqual(shorts["totals"]["published_count"], 1)
        self.assertEqual(shorts["totals"]["cost_per_publish"], 0.09)
        self.assertEqual(shorts["totals"]["iap_cents"], 110)
        self.assertEqual(shorts["trend"][0]["revenue_cents"], 120)
        self.assertEqual(shorts["totals"]["links"], 2)
        self.assertIsNone(shorts["totals"]["post_count"])
        self.assertIn("YouTube Shorts", shorts["ranking"][0]["label"])
        self.assertEqual(shorts["meta"]["platforms"], [SHORTS])
        self.assertEqual(shorts["quality"]["platforms"][SHORTS]["source_totals"]["revenue_cents"], 120)
        self.assertEqual(videos["totals"]["revenue_cents"], 390)
        self.assertEqual(self.read(SHORTS, actor=dict(ACTOR, role="user", user_id="bob"))["rows"], [])
        self.assertEqual(self.read(SHORTS, actor=dict(ACTOR, role="user", user_id="alice"))["totals"]["revenue_cents"], 120)
        self.assertEqual(self.read(SHORTS, group_by=["owner,drama"])["rows"][0]["platforms"], [SHORTS])
        timeline = self.read(SHORTS, group_by=["publish_template"])["template_timeline"]["rows"][0]
        self.assertEqual((timeline["platform"], timeline["counts"]), (SHORTS, [1]))
        options = routes.build_options(self.app, ACTOR)
        self.assertIn({"value": SHORTS, "label": "YouTube Shorts"}, options["options"]["platform"])
        self.assertIn(SHORTS, options["quality"]["platforms"])
        url = "/api/social-analytics/export.csv?start=" + DAY + "&end=" + DAY + "&platform=" + SHORTS
        csv = render(self.root, ACTOR, url)
        self.assertEqual(csv.status, 200)
        self.assertIn("youtube_shorts,YouTube Shorts", csv.body.decode())
        self.assertEqual(len(csv.body.decode().splitlines()), 2)
        self.assertEqual(self.read("youtube")["totals"]["revenue_cents"], 390)
        legacy = warehouse_reader.build_report(
            dict(self.app, SOCIAL_ANALYTICS_LEGACY_YOUTUBE=True), ACTOR, dict(self.query, platform=["youtube"]))
        self.assertEqual(legacy["totals"]["revenue_cents"], 510)
        self.assertEqual(len(legacy["rows"]), 1)
        self.assertEqual(self.read("youtube")["totals"]["revenue_cents"], 390)

    def test_shared_source_status_and_missing_income(self):
        path = self.root / "current.json"
        manifest = json.loads(path.read_text())
        manifest["iaa_coverage"] = {}
        path.write_text(json.dumps(manifest))
        result = self.read(SHORTS)
        self.assertIsNone(result["totals"]["iaa"])
        self.assertEqual(result["meta"]["iaa_missing_dates"], {"youtube_shorts:2284": [DAY]})
        manifest["catalog_errors"] = {"youtube:2284": "pending"}
        path.write_text(json.dumps(manifest))
        result = self.read("youtube", SHORTS)
        for channel in ("youtube", SHORTS):
            self.assertEqual(result["quality"]["platforms"][channel]["state"], "unavailable")
            self.assertIsNone(result["platform_totals"][channel]["published_count"])
            self.assertIsNone(result["platform_totals"][channel]["revenue"])

    def test_filter_never_resolves_cross_format_alias_or_conflicting_video(self):
        prefix = "z" * 32
        first = video(prefix + "1", youtube_shorts=True)
        second = dict(video(prefix + "2"), publications=first["publications"])
        for selection in (["youtube"], [SHORTS], ["youtube", SHORTS]):
            params = report.parameters(dict(self.query, platform=selection), split_shorts=True)
            result = report.summarize([first, second], [metric(campaign=prefix, date=DAY)], ACTOR, params, "now")
            self.assertEqual(result["totals"]["published_count"], 0)
            self.assertEqual(result["totals"]["revenue_cents"], 0)
            self.assertEqual(result["quality"]["publication_conflicts"], 1)
