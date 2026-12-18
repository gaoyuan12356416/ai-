import json
import unittest
from unittest.mock import patch

from features.social_analytics.adapters import normalized
from features.social_analytics.backend_scope import SCOPE, facebook_source, restrict
from features.social_analytics.report import ReportError, parameters, summarize
from features.social_daily_report.collector import present
from features.social_daily_report.report import build_cards, require_complete

DAY = "2026-10-20"


def link(platform="facebook", cid="6", owner="owner", published=True, date="2026-10-19", manual=False):
    site = dict(facebook="2049", youtube="2284", x="2116")[platform]
    row = normalized(platform, dict(
        key=(cid, "unrelated display name"), link_id=cid, site_id=site, owner=owner, owner_label=owner,
        tenant="tenant", channel="page", channel_label="Page", drama="drama", drama_label="Drama",
        language="en", date=date, excluded=False, link_type="manual" if manual else "auto",
        publications=[dict(id=platform + ":post:" + cid, date=date, kind="post")] if published else []))
    row["effect_source"] = dict(adset_id="page", ad_id="material")
    return row


def metric(platform="facebook", cid="6", cents=100, **updates):
    row = dict(platform=platform, site_id=dict(facebook="2049", youtube="2284", x="2116")[platform],
               date=DAY, campaign_id=cid, campaign="renamed campaign", adset_id="page", ad_id="material",
               revenue_cents=cents, refund_cents=0, installs=1, clicks=2, views=3, conversions=1)
    row.update(updates)
    return row


class BackendScopeTests(unittest.TestCase):
    def test_reused_legacy_id_does_not_enter_backend_person_totals(self):
        catalog = [link()]
        values = [metric(cents=123), metric(cents=78000, adset_id="legacy-page", ad_id="legacy-material")]
        _, kept, _, audit = restrict(catalog, values, DAY)
        self.assertEqual(sum(r["revenue_cents"] for r in kept), 123)
        self.assertEqual(audit["outside"][0]["revenue_cents"], 78000)
        self.assertEqual(audit["outside"][0]["reason"], "outside_backend_frozen_source_ids")

    def test_manual_shortlink_kept_without_publication_but_failed_post_excluded(self):
        catalog = [link("youtube", "yt", published=False, manual=True), link(cid="failed", published=False)]
        _, kept, _, audit = restrict(catalog, [metric("youtube", "yt", cents=400), metric(cid="failed", cents=999)], DAY)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["campaign_id"], "yt")
        self.assertEqual(audit["included_totals"]["revenue_cents"], 400)

    def test_manual_facebook_and_x_are_posts_not_standalone_shortlinks(self):
        for platform in ("facebook", "x"):
            with self.subTest(platform=platform):
                c, m, _, _ = restrict([link(platform, manual=True, published=False)], [metric(platform)], DAY)
                self.assertEqual(c, [])
                self.assertEqual(m, [])

    def test_future_publication_does_not_authorize_previous_day_effects(self):
        c, m, _, _ = restrict([link(date="2026-10-21")], [metric()], DAY)
        self.assertEqual((c, m), ([], []))

    def test_duplicate_identity_uses_confirmed_fact_without_double_counting(self):
        pending, published = link(published=False), link()
        c, m, _, _ = restrict([pending, published], [metric()], DAY)
        self.assertEqual(len(c), 1)
        self.assertEqual(m[0]["revenue_cents"], 100)

    def test_global_owner_conflict_is_not_resolved_by_scope_filter(self):
        with self.assertRaisesRegex(ReportError, "campaign ID"):
            restrict([link(owner="one"), link(owner="two", published=False)], [metric()], DAY)

    def test_source_proof_is_not_guessed_from_campaign_name(self):
        row = link()
        row.pop("effect_source")
        with self.assertRaises(ReportError):
            restrict([row], [metric()], DAY)
        _, kept, _, _ = restrict([link()], [metric(campaign="completely renamed")], DAY)
        self.assertEqual(kept[0]["revenue_cents"], 100)

    def test_scoped_zero_is_known_only_when_raw_source_date_was_present(self):
        c, m, coverage, audit = restrict([link()], [metric(cid="outside", cents=459351)], DAY)
        params = parameters({"start": [DAY], "end": [DAY], "platform": ["facebook"], "group_by": ["owner,platform"]})
        # Facebook has two independent sites; the second site also has a real source row.
        coverage["facebook:2310"] = {DAY}
        report = summarize(c, m, {"_system_report": True}, params, "snapshot", metric_coverage=coverage)
        report["meta"]["content_scope"] = SCOPE
        daily = present(report, DAY)
        require_complete(daily)
        self.assertEqual(daily["totals"]["revenue_cents"], 0)
        self.assertEqual(daily["totals"]["published_count"], 0)
        text = json.dumps(build_cards(daily, "chat"), ensure_ascii=False)
        self.assertNotIn("4,593.51", text)
        self.assertNotIn("未匹配发布记录", text)
        self.assertIn("手动短链", text)
        missing = summarize(c, [], {"_system_report": True}, params, "snapshot")
        with self.assertRaises(ValueError):
            require_complete(present(missing, DAY))

    def test_raw_facebook_query_preserves_source_id_dimensions(self):
        with patch("features.social_analytics.routes.query_source_rows", return_value=[metric()]) as query:
            rows, _ = facebook_source({}, DAY, DAY, "2049")
        self.assertIn("BINARY adset_id,BINARY ad_id", query.call_args.args[1])
        self.assertEqual(rows[0]["adset_id"], "page")

    def test_web_windows_are_disjoint_and_keep_exact_source_proof(self):
        from features.social_analytics import routes
        seen = []
        def query(app, sql, limit):
            import re
            first, last = re.search("dt BETWEEN '([^']+)' AND '([^']+)'", sql).groups()
            self.assertIn("BINARY adset_id IN", sql)
            self.assertIn("GROUP BY dt,BINARY campaign_id,BINARY adset_id,BINARY ad_id", sql)
            self.assertIn("UNION ALL", sql)
            self.assertEqual(app["SOCIAL_ANALYTICS_STATEMENT_TIMEOUT_MS"], 12000)
            seen.append((first, last))
            return [metric(date=first)]
        with patch.object(routes, "query_source_rows", side_effect=query):
            rows, _ = facebook_source({"SOCIAL_ANALYTICS_RANGE_WORKERS": 2},
                "2026-10-22", "2026-10-28", "2049", [("6", "page", "material")])
        self.assertEqual(sorted(seen), [("2026-10-22", "2026-10-25"), ("2026-10-26", "2026-10-28")])
        self.assertEqual({row["date"] for row in rows}, {"2026-10-22", "2026-10-26"})

    def test_failed_facebook_window_never_returns_partial_success(self):
        from features.social_analytics import routes
        def query(app, sql, limit):
            if "2026-10-26" in sql:
                raise ReportError("failed window", 503)
            return [metric(date="2026-10-22")]
        with patch.object(routes, "query_source_rows", side_effect=query):
            with self.assertRaisesRegex(ReportError, "failed window"):
                facebook_source({"SOCIAL_ANALYTICS_RANGE_WORKERS": 2},
                    "2026-10-22", "2026-10-28", "2049", [("6", "page", "material")])

    def test_facebook_combined_window_limit_is_not_bypassed(self):
        from features.social_analytics import routes
        def query(app, sql, limit):
            first = "2026-10-26" if "2026-10-26" in sql else "2026-10-22"
            return [metric(date=first, cid="6"), metric(date=first, cid="7")]
        with patch.object(routes, "query_source_rows", side_effect=query), patch.object(routes, "MAX_ROWS", 3):
            with self.assertRaisesRegex(ReportError, "上限"):
                facebook_source({"SOCIAL_ANALYTICS_RANGE_WORKERS": 2},
                    "2026-10-22", "2026-10-28", "2049", [("6", "page", "material"), ("7", "page", "material")])

    def test_candidate_page_read_cannot_accept_cross_tuple_or_case_collision(self):
        from features.social_analytics import routes
        candidates = [metric(cid="AbC", ad_id="one"), metric(cid="xyz", ad_id="two"),
                      metric(cid="AbC", ad_id="two", cents=90000),
                      metric(cid="abc", ad_id="one", cents=80000),
                      metric(cid="AbC", adset_id="Page", ad_id="one", cents=70000),
                      metric(cid="", adset_id="", ad_id="", cents=0, _coverage_only=1)]
        allowed = [("AbC", "page", "one"), ("xyz", "page", "two")]
        with patch.object(routes, "query_source_rows", return_value=candidates):
            rows, _ = facebook_source({}, DAY, DAY, "2049", allowed)
        self.assertEqual(sum(row["revenue_cents"] for row in rows), 200)
        self.assertEqual(len(rows), 3)
        self.assertTrue(any(row.get("_coverage_only") for row in rows))

    def test_daily_scope_uses_frozen_exact_triples_and_keeps_coverage(self):
        from features.social_analytics import routes
        candidates = [metric(), metric(cid="outside", cents=90000),
                      metric(cid="", adset_id="", ad_id="", cents=0, _coverage_only=1)]
        settings = {"SOCIAL_DAILY_FB_SOURCES": {"2049": [("6", "page", "material")]}}
        def read(app, sql, limit):
            return candidates[-1:] if "_coverage_only" in sql else candidates[:-1]
        with patch.object(routes, "query_source_rows", side_effect=read) as query:
            rows, _ = facebook_source(settings, DAY, DAY, "2049")
        statements = [call.args[1] for call in query.call_args_list]
        self.assertTrue(any("FORCE INDEX(adset_dt)" in sql and "BINARY adset_id IN" in sql for sql in statements))
        self.assertEqual(sum("_coverage_only" in sql for sql in statements), 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(row["revenue_cents"] for row in rows), 100)

    def test_blank_2310_group_is_not_the_date_marker_and_does_not_credit_an_owner(self):
        from features.social_analytics import routes
        blank = metric(cid="", adset_id="", ad_id="", site_id="2310", clicks=3, views=65, installs=0)
        marker = dict(blank, _coverage_only=1, _source_stamp=[37612, "same"], clicks=0, views=0,
                      revenue_cents=0, conversions=0)
        owned = metric(site_id="2310")
        settings = {"SOCIAL_DAILY_FB_SOURCES": {"2310": [("6", "page", "material")]}}
        def read(app, sql, limit):
            if "_coverage_only" in sql:
                return [dict(marker)]
            self.assertIn("FORCE INDEX(sd)", sql)
            self.assertIn("BINARY campaign_id,BINARY adset_id,BINARY ad_id", sql)
            return [blank, dict(blank, ad_id=None), owned]
        with patch.object(routes, "query_source_rows", side_effect=read) as query:
            rows, _ = facebook_source(settings, DAY, DAY, "2310")
        self.assertEqual(query.call_count, 3)
        self.assertEqual([r for r in rows if not r.get("_coverage_only")], [owned])
        self.assertEqual(sum(r["clicks"] for r in rows), owned["clicks"])
        self.assertEqual(len(rows), 2)

    def test_real_duplicate_or_double_date_marker_still_fails(self):
        from features.social_analytics import routes
        for row in (metric(), metric(cid="", adset_id="", ad_id="", _coverage_only=1)):
            with patch.object(routes, "query_source_rows", return_value=[row, dict(row)]):
                with self.assertRaisesRegex(ReportError, "来源数据不完整"):
                    facebook_source({}, DAY, DAY, "2049")

    def test_daily_pages_are_batched_and_source_is_verified(self):
        from features.social_analytics import routes
        allowed = [(str(i), "page-%03d" % i, "material") for i in range(130)]
        def read(app, sql, limit):
            if "_coverage_only" in sql:
                return [metric(cid="", adset_id="", ad_id="", cents=0, _coverage_only=1)]
            self.assertIn("FORCE INDEX(adset_dt)", sql)
            self.assertIn("AND BINARY adset_id IN", sql)
            included = [t for t in allowed if "CONVERT(0x" + t[1].encode().hex() + " USING utf8mb4)" in sql]
            self.assertLessEqual(len(included), 64)
            return [metric(cid=t[0], adset_id=t[1]) for t in included]
        with patch.object(routes, "query_source_rows", side_effect=read) as query:
            rows, _ = facebook_source({"SOCIAL_DAILY_FB_SOURCES": {"2049": allowed}}, DAY, DAY, "2049")
        self.assertEqual(query.call_count, 5)
        self.assertEqual(sum(row["revenue_cents"] for row in rows), 13000)
        self.assertEqual(len(rows), 131)

    def test_daily_failed_batch_never_returns_partial_source(self):
        from features.social_analytics import routes
        allowed = [(str(i), "page-%03d" % i, "material") for i in range(65)]
        def read(app, sql, limit):
            if allowed[-1][1].encode().hex() in sql:
                raise ReportError("failed batch", 503)
            return [metric()]
        with patch.object(routes, "query_source_rows", side_effect=read):
            with self.assertRaisesRegex(ReportError, "failed batch"):
                facebook_source({"SOCIAL_DAILY_FB_SOURCES": {"2049": allowed}}, DAY, DAY, "2049")

    def test_daily_empty_scope_still_requires_real_source_date_coverage(self):
        from features.social_analytics import routes
        coverage = metric(cid="", adset_id="", ad_id="", cents=0, _coverage_only=1)
        with patch.object(routes, "query_source_rows", return_value=[coverage]) as query:
            rows, _ = facebook_source({"SOCIAL_DAILY_FB_SOURCES": {"2049": []}}, DAY, DAY, "2049")
        self.assertEqual(query.call_count, 2)
        self.assertEqual(rows, [coverage])

    def test_hot_page_and_site_over_fifty_thousand_exact_groups(self):
        import bisect
        import re
        from features.social_analytics import routes
        allowed = [(str(i), "page", "material") for i in range(50003)]
        keys = sorted(k[0] for k in allowed)
        coverage = metric(cid="", adset_id="", ad_id="", cents=0, _coverage_only=1)
        def read(app, sql, limit):
            if "_coverage_only" in sql:
                return [dict(coverage, _source_stamp=[50003, "same"])]
            self.assertIn("ORDER BY BINARY adset_id,BINARY campaign_id,BINARY ad_id", sql)
            seek = re.search(r"\) > \(0x[0-9a-f]+,0x([0-9a-f]+),0x[0-9a-f]+\)", sql)
            start = bisect.bisect(keys, bytes.fromhex(seek[1]).decode()) if seek else 0
            return [metric(cid=k, adset_id="page") for k in keys[start:start+limit]]
        with patch.object(routes, "query_source_rows", side_effect=read):
            rows, _ = facebook_source({"SOCIAL_DAILY_FB_SOURCES":{"2049":allowed}}, DAY, DAY, "2049")
        self.assertEqual({r["campaign_id"] for r in rows if not r.get("_coverage_only")}, {k[0] for k in allowed})
        self.assertEqual(sum(r["revenue_cents"] for r in rows), 5000300)

    def test_mid_read_refresh_invalidates_all_batches(self):
        from features.social_analytics import routes
        coverage = metric(cid="", adset_id="", ad_id="", cents=0, _coverage_only=1)
        with patch.object(routes, "query_source_rows", side_effect=[[dict(coverage,_source_stamp=[1])],
                [metric()], [dict(coverage,_source_stamp=[2])]]):
            with self.assertRaises(ReportError):
                facebook_source({"SOCIAL_DAILY_FB_SOURCES":{"2049":[("6","page","material")]}}, DAY, DAY,"2049")

    def test_candidate_overflow_fails_before_exact_tuple_filter(self):
        from features.social_analytics import routes
        with patch.object(routes, "MAX_ROWS", 1), patch.object(routes, "query_source_rows",
                return_value=[metric(cid="outside"), metric(cid="also-outside")]):
            with self.assertRaisesRegex(ReportError, "上限"):
                facebook_source({}, DAY, DAY, "2049", [("6", "page", "material")])


if __name__ == "__main__":
    unittest.main()
