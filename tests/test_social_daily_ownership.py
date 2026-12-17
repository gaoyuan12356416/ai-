import json
import unittest
from unittest.mock import patch

from features.social_analytics.backend_scope import restrict
from features.social_analytics.report import parameters, summarize
from features.social_daily_report import billing, ownership
from features.social_daily_report.collector import present
from features.social_daily_report.report import build_cards, require_complete
from test_social_daily_billing import DAY, baseline, bill, link
from test_social_tt_broadcast import DAY as TT_DAY, group, metric, payment, post


def tiktok_report(recipient="u", departed=(), site_tenant="t"):
    catalog = [dict(post("1", "Post"), tiktok_site_tenant=site_tenant)]
    selected, facts, coverage, _ = restrict(catalog, [
        metric("1", "Post", 3786), metric("0001", "TTpost", 16713)], TT_DAY)
    query = parameters({"start": [TT_DAY], "end": [TT_DAY], "platform": ["tiktok"]})
    shared = summarize(selected, facts, {"_system_report": True}, query, "snapshot", metric_coverage=coverage)
    shared["meta"]["content_scope"] = "ai_backend_confirmed_publications_and_manual_shortlinks"
    report = present(shared, TT_DAY)
    purchases = [payment(1, "Post", 3242), dict(payment(2, "TTpost", 14197), campaign_id="0001"),
                 dict(payment(3, "Other", 1998), user_key="b"*64)]
    ad_groups = [group("Post", 3242, 544),
                 dict(group("TTpost", 14197, 140), campaign_id="0001"),
                 group("Other", 1998, 378)]
    sums = billing.aggregate(catalog, purchases, TT_DAY, ad_groups)
    billing.apply(report, sums)
    with patch.object(ownership, "CONFIG") as config:
        config.read_text.return_value = json.dumps(dict(tenant="t", tt_user_id=recipient, departed_user_ids=departed))
        return ownership.apply_rules(report, sums, catalog)


class DailyOwnershipTests(unittest.TestCase):
    def test_whole_original_tiktok_bucket_is_credited_once_and_payers_deduplicated(self):
        report = tiktok_report()
        require_complete(report)
        person, = report["rows"]
        pending = report["unassigned"]
        self.assertEqual((person["revenue_cents"], pending["revenue_cents"]), (20499, 0))
        self.assertEqual((person["iap_cents"], person["iaa_cents"]), (19437, 1062))
        self.assertEqual((person["conversions"], pending["conversions"], report["totals"]["conversions"]), (2, 0, 2))
        self.assertEqual((person["installs"], pending["installs"], person["published_count"]), (1, 1, 1))
        tt = report["platforms"]["tiktok"]
        self.assertEqual(tt["assigned_income"]["revenue_cents"], 20499)
        self.assertEqual(tt["unassigned_income"]["revenue_cents"], 0)
        self.assertEqual(tt["totals"]["revenue_cents"], 20499)
        text = json.dumps(build_cards(report, "chat"), ensure_ascii=False)
        for token in ("$167.13", "$161.95", "$5.18", "$204.99", "1 位发布人"):
            self.assertIn(token, text)
        self.assertNotIn("通用短链及待归属", text)

    def test_recipient_without_personal_posts_has_no_synthetic_traffic(self):
        report = tiktok_report(recipient="target", departed=["u"])
        require_complete(report)
        person, = report["rows"]
        self.assertEqual((person["owner"], person["revenue_cents"], person["published_count"]), ("target", 16713, 0))
        self.assertEqual(report["unassigned"]["revenue_cents"], 3786)
        self.assertEqual(report["unassigned"]["published_count"], 1)
        self.assertEqual(person["clicks"], 0)

    def test_tenant_mismatch_or_departed_recipient_keeps_revenue_unassigned(self):
        for changes, expected in ((dict(site_tenant="other"), 16713), (dict(departed=["u"]), 20499)):
            report = tiktok_report(**changes)
            self.assertEqual(report["unassigned"]["revenue_cents"], expected)
            self.assertEqual(report["platforms"]["tiktok"]["unassigned_income"]["revenue_cents"], expected)
            self.assertIsNone(report["daily_attribution"]["tt_recipient"])

    def test_departures_and_system_rows_are_one_unranked_group(self):
        catalog = [link("x", "a", "former"), link("x", "b", "another"),
                   link("youtube", "c", "former"), link("x", "system", "__unassigned_x_pool__"),
                   link("x", "kept", "active")]
        catalog[-1]["owner_label"] = "former"
        payments = [bill(1, cid="a"), bill(2, cid="b"), bill(3, "youtube", "c"),
                    bill(4, cid="system", user="second"), bill(5, cid="kept")]
        ads = [dict(site_id="2116", date=DAY, campaign_id="b", iaa_cents=25, ad_events=4)]
        sums = billing.aggregate(catalog, payments, DAY, ads)
        report = billing.apply(baseline(catalog), sums)
        before = dict(report["totals"])
        departed = {("tenant", "former"), ("tenant", "another"), ("different", "active")}
        ownership._unassigned(report, sums, departed, sums["tt_unassigned"])
        require_complete(report)
        self.assertEqual(report["totals"], before)
        self.assertEqual([p["owner"] for p in report["rows"]], ["active"])
        pending = report["unassigned"]
        self.assertEqual((pending["iap_cents"], pending["iaa_cents"], pending["revenue_cents"]), (400, 25, 425))
        self.assertEqual((pending["installs"], pending["clicks"], pending["views"]), (12, 40, 80))
        self.assertEqual((pending["published_count"], pending["refund_cents"], pending["conversions"]), (4, 68, 2))
        self.assertEqual(pending["platforms"]["x"]["conversions"], 2)
        self.assertEqual(pending["platforms"]["youtube"]["conversions"], 1)
        self.assertEqual(len(report["shared_report"]["all_rows"]), 5)
        text = json.dumps(build_cards(report, "chat"), ensure_ascii=False)
        self.assertIn("1 位发布人", text)
        self.assertIn("**待归属**", text)
        self.assertNotIn("02 ·", text)
        self.assertNotIn("another", text)
        self.assertNotIn("__unassigned_x_pool__", text)
        pending["platforms"]["x"]["installs"] = None
        with self.assertRaisesRegex(ValueError, "metrics_incomplete"):
            require_complete(report)
