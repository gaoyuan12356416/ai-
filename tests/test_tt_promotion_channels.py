import json
from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from features.tt_promotion import channels, homepage_bios, http_server


class ChannelTests(unittest.TestCase):
    def setUp(self):
        authorization = patch("features.tt_promotion.backend_auth.metadata", return_value=({}, ""))
        authorization.start()
        self.addCleanup(authorization.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "new.sqlite3"
        channels.initialize(self.path)
        self.actor = {"user_id": "a", "tenant_key": "A", "role": "user"}
        self.policy = dict(
            privacy_level="PUBLIC_TO_EVERYONE",
            allow_comment=True,
            allow_duet=False,
            allow_stitch=False,
            brand_content_toggle=False,
            brand_organic_toggle=True,
            is_aigc=False,
        )
        self.source = {
            "items": [
                {
                    "account_id": "10",
                    "account_link": "https://vm.tiktok.com/example/",
                    "publish_eligible": True,
                    "account_settings": dict(self.policy, configured=True),
                }
            ]
        }

    def test_public_bio_updates_keeps_transient_result_and_clears_removed_link(self):
        self.source["items"][0]["account_link"] = "https://www.tiktok.com/@demo"
        channels.directory_ids(self.actor, self.source, self.path)
        def fields(text, link, **stats):
            return homepage_bios.public_fields({"statusCode": 0, "userInfo": {**stats, "user": {
                "uniqueId": "demo", "signature": text, "bioLink": {"link": link}
            }}}, "demo")
        url = self.source["items"][0]["account_link"]
        raw = " 🎬 <Watch>\n第二行 "
        link = "https://example.com/tt?r=a&v=1"
        with patch.object(channels, "promotion_db", return_value=self.path), \
                patch.object(channels, "public_accounts", return_value=self.source), \
                patch.object(homepage_bios, "fetch", side_effect=[
                    fields(raw, link, statsV2={"followerCount": "1234"}, stats={"followerCount": 1200}),
                    ValueError(), fields("", "", stats={"followerCount": 0})]):
            homepage_bios.refresh()
            first = homepage_bios.snapshot(self.path)[url]
            self.assertEqual((first["followers"], first["followers_source"]), (1234, "statsV2"))
            self.assertEqual((first["text"], first["link"]), (raw, link))
            homepage_bios.refresh()
            self.assertEqual(homepage_bios.snapshot(self.path)[url], dict(first, stale=True))
            homepage_bios.refresh()
            last = homepage_bios.snapshot(self.path)[url]
            self.assertEqual((last["followers"], last["followers_source"]), (0, "stats"))
            self.assertEqual((last["status"], last["text"], last["link"]), ("ok", "", ""))
        self.assertEqual(fields("", "javascript:alert(1)")["link"], "")
        self.assertEqual(homepage_bios.public_fields({"statusCode": 10221}, "demo")["status"], "unavailable")
        with self.assertRaises(ValueError):
            homepage_bios.public_fields({"statusCode": 0, "userInfo": {"user": {
                "uniqueId": "different", "signature": raw}}}, "demo")
        self.assertFalse(homepage_bios.tiktok_url("https://www.tiktok.com@example.org/@demo"))

    def test_authorization_fetches_only_verified_handle_and_survives_hourly_race(self):
        url = "https://www.tiktok.com/@new"
        other = "https://www.tiktok.com/@other"
        old = {"checked_at": "2020-01-01", "username": "other", "followers": 8}
        homepage_bios.save_results(self.path, {other: old})
        before = homepage_bios.snapshot(self.path)
        profile = {"username": "new", "followers": 0, "followers_source": "statsV2"}
        with patch.object(homepage_bios, "fetch", return_value=profile) as fetch:
            homepage_bios.refresh_authorized(self.path, "New")
            fetch.assert_called_once_with(url)
        # An hourly run enumerated members before the authorization arrived.
        homepage_bios.save_results(self.path, {other: old}, before)
        saved = homepage_bios.snapshot(self.path)
        self.assertEqual(saved[other], old)
        self.assertEqual(saved[url]["followers"], 0)
        self.assertEqual(homepage_bios.channel_profile(saved, "https://vm.tiktok.com/short/",
                                                      {"username": "New"}), saved[url])
        with patch.object(homepage_bios, "fetch", side_effect=ValueError("unavailable")):
            homepage_bios.refresh_authorized(self.path, "New")
        homepage_bios.save_results(self.path, {url: dict(profile, followers=99, checked_at="2020-01-01")})
        self.assertEqual(homepage_bios.snapshot(self.path)[url], saved[url])

    def test_missing_and_invalid_follower_metrics_keep_bio(self):
        for stats in ({}, {"statsV2": []}, {"stats": {"followerCount": True}},
                      {"statsV2": {"followerCount": "1.2K"}, "stats": {"followerCount": -1}}):
            info = dict(stats, user={"uniqueId": "demo", "signature": "Profile"})
            result = homepage_bios.public_fields({"statusCode": 0, "userInfo": info}, "demo")
            self.assertEqual((result["text"], result["followers"], result["followers_source"]), ("Profile", None, None))
        self.assertEqual(homepage_bios.follower_measurement({"statsV2": {}, "stats": {"followerCount": 14}}), (14, "stats"))

    def test_channel_followers_prefer_exact_count_from_same_profile(self):
        accounts = self.source["items"]
        url = "https://www.tiktok.com/@demo"
        accounts[0]["account_link"] = url
        accounts.append({"account_id": "11", "account_link": "https://www.tiktok.com/@other"})
        bio = {}
        with patch.object(homepage_bios, "snapshot", return_value={url: bio}), \
                patch("features.tt_promotion.profiles.profiles_for_accounts", return_value={"accounts": {}, "meta": {}}), \
                patch.object(channels, "handoff", return_value=defaultdict(channels._stats)):
            for homepage, legacy, expected in (
                ({"followers": 31, "followers_source": "statsV2"}, 15, 31),
                ({"followers": 0, "followers_source": "statsV2"}, 15, 0),
                ({"followers": 31, "followers_source": "statsV2"}, None, 31),
                ({"followers": 30, "followers_source": "stats"}, 0, 0),
                ({"followers": 30, "followers_source": "stats"}, None, 30),
                ({"followers": 31}, 15, 15),
                ({"followers": 31}, None, 31),
                ({}, 15, 15),
                ({}, None, None),
            ):
                with self.subTest(homepage=homepage, legacy=legacy):
                    bio.clear()
                    bio.update(homepage)
                    accounts[0].update(fan_count=legacy, has_metric_snapshot=int(legacy is not None))
                    result = channels.channel_data(self.actor, facts=self.source, path=self.path)["items"]
                    self.assertEqual({r["account_id"]: r["followers"] for r in result}, {"10": expected, "11": None})

    def test_new_channel_default_on_manual_and_oauth_admission(self):
        from features.tt_promotion import backend_auth
        default = (Path(__file__).resolve().parents[1] / "ops/tt-promotion/new-channel-policy.json").read_text()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO promotion_channel_default_policy VALUES(?,?)", ("A", default))
        channels.directory_ids(self.actor, {"items": []}, self.path)
        facts = {"items": [{"account_id": aid, "publish_eligible": True} for aid in ("10", "11")]}
        channels.change_membership(self.actor, {"account_ids": ["10"]}, facts=facts, path=self.path)
        grant = {"channel_id": "11", "last_authorized_at": 10, "backend_authorized": True}
        with closing(sqlite3.connect(self.path)) as db, db:
            backend_auth.add_authorized_members(db, "A", [grant])
        rows = channels.channel_data(self.actor, facts=facts, path=self.path, with_handoff=False)["items"]
        self.assertEqual({r["account_id"] for r in rows}, {"10", "11"})
        for row in rows:
            self.assertTrue(row["eligible"])
            self.assertEqual(set(row["publish_policy"]), set(channels.POLICY_FIELDS))
            for policy in (row["publish_policy"], row["account_settings"]):
                self.assertEqual(policy["privacy_level"], "PUBLIC_TO_EVERYONE")
                self.assertIs(policy["allow_comment"], True)
                self.assertIs(policy["is_aigc"], True)
                self.assertFalse(any(policy[k] for k in ("allow_duet", "allow_stitch", "brand_content_toggle", "brand_organic_toggle")))

        live = dict(privacy_level_options=["PUBLIC_TO_EVERYONE"], comment_disabled=False,
                    duet_disabled=False, stitch_disabled=False)
        with patch.object(channels, "creator_info", return_value=live):
            channels.save_settings(self.actor, {"account_ids": ["11"], "settings": {"publish_policy": self.policy}},
                                   facts, self.path)
        channels.change_membership(self.actor, {"account_ids": ["11"]}, remove=True, facts=facts, path=self.path)
        grant["last_authorized_at"] = 10**10
        new_grant = dict(grant, channel_id="12")
        with closing(sqlite3.connect(self.path)) as db, db:
            backend_auth.add_authorized_members(db, "A", [grant, new_grant])
            backend_auth.add_authorized_members(db, "A", [grant])
        self.assertEqual(channels.directory_ids(self.actor, facts, self.path), {"10", "12"})
        saved = channels._setting_rows(self.path, "A")["11"]
        self.assertEqual((json.loads(saved["policy_json"]), saved["enabled"]), (self.policy, 0))
        other = dict(self.actor, tenant_key="B")
        channels.directory_ids(other, {"items": []}, self.path)
        channels.change_membership(other, {"account_ids": ["10"]}, facts=facts, path=self.path)
        self.assertEqual(channels._setting_rows(self.path, "B"), {})
        with closing(sqlite3.connect(self.path)) as db, db:
            backend_auth.add_authorized_members(db, "B", [grant])
        self.assertEqual(channels.directory_ids(other, facts, self.path), {"10", "11"})

    def test_first_edit_seeds_independent_policy_and_unknown_bulk_is_atomic(self):
        channels.save_settings(
            self.actor, {"account_ids": ["10"], "settings": {"enabled": False}}, self.source, self.path
        )
        channels.save_settings(
            self.actor,
            {"account_ids": ["10"], "settings": {"drama_language": "pt_BR"}},
            {
                "items": [
                    {
                        "account_id": "10",
                        "account_settings": dict(self.policy, configured=True, allow_comment=False),
                    }
                ]
            },
            self.path,
        )
        with self.assertRaises(channels.ChannelError):
            channels.save_settings(
                self.actor,
                {"account_ids": ["10", "11"], "settings": {"enabled": True}},
                self.source,
                self.path,
            )
        row = channels._setting_rows(self.path, "A")["10"]
        self.assertEqual((row["enabled"], row["language"], row["version"]), (0, "pt-br", 2))
        self.assertTrue(json.loads(row["policy_json"])["allow_comment"])
        self.assertEqual(channels._setting_rows(self.path, "B"), {})

    def test_new_account_can_configure_without_legacy_row(self):
        facts = {"items": [{"account_id": "11", "publish_eligible": True}]}
        live = dict(
            privacy_level_options=["PUBLIC_TO_EVERYONE"],
            comment_disabled=False,
            duet_disabled=False,
            stitch_disabled=False,
        )
        with patch.object(channels, "creator_info", return_value=live):
            channels.save_settings(
                self.actor,
                {"account_ids": ["11"], "settings": {"publish_policy": self.policy}},
                facts,
                self.path,
            )
            with self.assertRaises(Exception) as exc:
                channels.save_settings(
                    self.actor,
                    {
                        "account_ids": ["11"],
                        "settings": {"publish_policy": dict(self.policy, privacy_level="SELF_ONLY")},
                    },
                    facts,
                    self.path,
                )
            self.assertEqual(exc.exception.status, 409)
        self.assertEqual(
            json.loads(channels._setting_rows(self.path, "A")["11"]["policy_json"]), self.policy
        )

    def test_fresh_channel_inherits_basics_and_first_use_never_replaces_a_choice(self):
        fresh = {"items": [{"source_account_id": "11", "publish_eligible": True}]}
        args = {"account_ids": ["11"], "first_use": True, "settings": {"publish_policy": self.policy}}
        with patch("features.tt_promotion.profiles.profiles_for_accounts", return_value={"meta": {}, "accounts": {}}):
            def read(facts):
                return channels.channel_data(self.actor, path=self.path, facts=facts, with_handoff=False)["items"][0]
            new = read(fresh)
            self.assertEqual((new["enabled"],new["drama_language"],new["eligible"],new["policy_source"]), (True,"en",False,"unset"))
            self.assertEqual(channels._setting_rows(self.path,"A"), {})
            legacy = {"items": [dict(fresh["items"][0], account_settings=dict(self.policy, configured=True, drama_language="es"))]}
            inherited = read(legacy)
            self.assertEqual((inherited["eligible"], inherited["drama_language"], inherited["policy_source"]), (True,"es","account"))
            self.assertTrue(channels.save_settings(self.actor,args,legacy,self.path)["already_configured"])
            with patch.object(channels,"creator_info",return_value=dict(privacy_level_options=["PUBLIC_TO_EVERYONE"],comment_disabled=False,duet_disabled=False,stitch_disabled=False)):
                self.assertEqual(channels.save_settings(self.actor,args,fresh,self.path)["updated"],1)
            retry = dict(args, settings={"publish_policy":dict(self.policy,privacy_level="SELF_ONLY")})
            self.assertTrue(channels.save_settings(self.actor,retry,fresh,self.path)["already_configured"])
            configured = read(fresh)
            self.assertEqual((configured["eligible"],configured["policy_source"],configured["publish_policy"]["privacy_level"]), (True,"channel","PUBLIC_TO_EVERYONE"))

    def test_two_independent_permissions_and_old_item_containment(self):
        nav = json.loads(
            (Path(__file__).resolve().parents[1] / "static" / "navigation.json").read_text(encoding="utf8")
        )
        for key, allow, deny in [
            ("tt_promotion_channels", "ttPromotionChannels", "ttPromotionAuto"),
            ("tt_promotion_auto", "ttPromotionAuto", "ttAccountSettings"),
            ("tt_posts", "ttAccountSettings", "ttPromotionAuto"),
        ]:
            actor = dict(self.actor, permissions={key: True})
            self.assertTrue(http_server.permitted(actor, allow, nav))
            self.assertFalse(http_server.permitted(actor, deny, nav))

    def test_port_list_uses_channel_access_and_current_schedules_only(self):
        nav = json.loads((Path(__file__).resolve().parents[1] / "static/navigation.json").read_text(encoding="utf8"))
        operator = dict(self.actor, permissions={"tt_promotion_channels": True})
        picker = dict(self.actor, permissions={"tt_promotion_auto": True})
        facts = {"items": self.source["items"] + [{"account_id": "11"}]}
        stats = defaultdict(channels._stats)
        new = dict(source="promotion", id=1, name="新模板")
        old = dict(source="auto_template", id=1, name="旧模板")
        pool = dict(source="material_pool", id="daily", name="素材池频道排期")
        stats["10"].update(new_templates=[new, new], old_templates=[old, pool])
        stats["11"]["inflight"].append({"id": 7, "source": "direct_test"})
        with patch.object(channels, "promotion_db", return_value=self.path), patch.object(
            channels, "public_accounts", return_value=facts
        ), patch.object(channels, "handoff", return_value=stats) as plans:
            def rows(actor):
                result = http_server.dispatch("GET", "/channels", {"section": "handoff"}, actor, nav)
                return {row["account_id"]: row for row in result["items"]}

            listing = rows(operator)
            self.assertEqual(plans.call_count, 1)
            self.assertEqual(listing["10"]["publishing_ports"], [new, old, pool])
            self.assertEqual(listing["11"]["publishing_ports"], [])
            self.assertNotIn("publishing_ports", rows(picker)["10"])
            channels.save_settings(operator, {"account_ids": ["10"], "settings": {"enabled": False}}, facts, self.path)
            self.assertEqual(rows(operator)["10"]["publishing_ports"], [old, pool])
            plans.side_effect = sqlite3.OperationalError("read failed")
            self.assertIsNone(rows(operator)["10"]["publishing_ports"])

    def test_profile_failure_keeps_account_policy_progress_and_pending_legacy_job(self):
        stats = defaultdict(channels._stats)
        stats["10"].update(today_published=2, slots={"a", "b", "c"})
        stats["10"]["inflight"].append({"id": 9, "source": "direct_test", "status": "unknown"})
        with patch("features.tt_promotion.profiles.profiles_for_accounts", side_effect=ValueError("invalid snapshot")), patch.object(
            channels, "handoff", return_value=stats
        ):
            data = channels.channel_data(self.actor, detail="10", path=self.path, facts=self.source)
        item = data["channel"]
        self.assertEqual(item["account_link"], self.source["items"][0]["account_link"])
        self.assertEqual(set(data["meta"]["module_errors"]), {"profile"})
        self.assertEqual((item["eligible"], item["enabled"], item["today_published"], item["today_expected"]), (True, True, 2, 3))
        self.assertEqual((item["legacy_scheduled"], item["legacy_conflict"], item["legacy_inflight_count"]), (False, True, 1))
        self.assertIsNone(item["has_profile"])
        self.assertIsNone(item["revenue_28d"])
        self.assertTrue(data["handoff"]["available"])

    def test_unavailable_handoff_is_unknown_including_when_income_is_available(self):
        profile = {"accounts": {"10": {"status": "available", "windows": {"28d": {"revenue_cents": 512}}}}, "meta": {"status": "complete"}}
        with patch("features.tt_promotion.profiles.profiles_for_accounts", return_value=profile), patch.object(
            channels, "handoff", side_effect=sqlite3.OperationalError("read failed")
        ):
            data = channels.channel_data(self.actor, detail="10", path=self.path, facts=self.source)
        item = data["channel"]
        self.assertEqual(set(data["meta"]["module_errors"]), {"handoff"})
        self.assertFalse(data["handoff"]["available"])
        self.assertEqual(item["revenue_28d"], 5.12)
        for key in ["legacy_conflict", "legacy_scheduled", "today_published", "today_expected"]:
            self.assertIsNone(item[key])

    def test_module_retry_reads_only_requested_source(self):
        profile = {"accounts": {}, "meta": {}}
        with patch("features.tt_promotion.profiles.profiles_for_accounts", return_value=profile) as portraits, patch.object(
            channels, "handoff", return_value=defaultdict(channels._stats)
        ) as plans:
            for section in ["profile", "handoff"]:
                portraits.reset_mock()
                plans.reset_mock()
                data = channels.channel_data(self.actor, path=self.path, facts=self.source, section=section)
                self.assertEqual(data["meta"]["section"], section)
                self.assertEqual(portraits.call_count, int(section == "profile"))
                self.assertEqual(plans.call_count, int(section == "handoff"))
            with self.assertRaises(channels.ChannelError):
                channels.channel_data(self.actor, path=self.path, facts=self.source, section="other")

    def test_directory_preserves_existing_and_new_sync_requires_explicit_add(self):
        self.assertEqual(channels.directory_ids(self.actor, self.source, self.path), {"10"})
        facts = {"items": self.source["items"] + [{"account_id": "11", "display_name": "New channel"}]}
        candidates = channels.add_candidates(self.actor, facts, self.path)["items"]
        self.assertEqual([(r["account_id"], r["nickname"]) for r in candidates], [("11", "New channel")])
        with patch("features.tt_promotion.profiles.profiles_for_accounts", return_value={"meta": {}, "accounts": {}}):
            data = channels.channel_data(self.actor, path=self.path, facts=facts, with_handoff=False)
            self.assertEqual([r["account_id"] for r in data["items"]], ["10"])
        for count in (1, 0):
            result = channels.change_membership(self.actor, {"account_ids": ["11"]}, facts=facts, path=self.path)
            self.assertEqual(result["updated"], count)
        self.assertEqual(channels.add_candidates(self.actor, facts, self.path)["items"], [])
        with self.assertRaises(channels.ChannelError):
            channels.change_membership(self.actor, {"account_ids": ["12"]}, facts=facts, path=self.path)
        self.assertEqual(channels.directory_ids(self.actor, facts, self.path), {"10", "11"})

    def test_delete_is_persistent_tenant_scoped_and_restore_keeps_policy_paused(self):
        channels.save_settings(self.actor, {"account_ids": ["10"], "settings": {"drama_language": "es"}}, self.source, self.path)
        old = channels._setting_rows(self.path, "A")["10"]
        for count in (1, 0):
            result = channels.change_membership(self.actor, {"account_ids": ["10"]}, remove=True, facts=self.source, path=self.path)
            self.assertEqual(result["updated"], count)
        channels.initialize(self.path)
        self.assertEqual(channels.directory_ids(self.actor, self.source, self.path), set())
        self.assertEqual(channels.directory_ids(dict(self.actor, tenant_key="B"), self.source, self.path), {"10"})
        with self.assertRaises(channels.ChannelError):
            channels.save_settings(self.actor, {"account_ids": ["10"], "settings": {"enabled": True}}, self.source, self.path)
        with patch("features.tt_promotion.profiles.profiles_for_accounts", return_value={"meta": {}, "accounts": {}}):
            self.assertEqual(channels.channel_data(self.actor, path=self.path, facts=self.source, with_handoff=False)["items"], [])
            with self.assertRaises(channels.ChannelError):
                channels.channel_data(self.actor, detail="10", path=self.path, facts=self.source)
            historical = channels.channel_data(self.actor, path=self.path, facts=self.source, with_handoff=False, include_removed=True)["items"]
            self.assertFalse(historical[0]["enabled"])
        candidate = channels.add_candidates(self.actor, self.source, self.path)["items"][0]
        self.assertTrue(candidate["paused"])
        channels.change_membership(self.actor, {"account_ids": ["10"]}, facts=self.source, path=self.path)
        restored = channels._setting_rows(self.path, "A")["10"]
        self.assertEqual((restored["language"], restored["policy_json"]), (old["language"], old["policy_json"]))
        self.assertEqual((restored["enabled"], restored["version"]), (0, old["version"] + 1))

    def test_missing_source_does_not_initialize_empty_directory(self):
        unavailable = {"items": [], "account_source_available": False}
        with self.assertRaises(channels.ChannelError):
            channels.add_candidates(self.actor, unavailable, self.path)
        self.assertEqual(channels.directory_ids(self.actor, self.source, self.path), {"10"})

    def test_membership_endpoints_require_channel_permission(self):
        nav = json.loads((Path(__file__).resolve().parents[1] / "static/navigation.json").read_text(encoding="utf8"))
        for method, endpoint in (("GET", "/channels/candidates"), ("POST", "/channels/add"), ("POST", "/channels/10/delete"),
                                 ("GET", "/channels/refresh"), ("POST", "/channels/refresh")):
            with self.assertRaises(channels.ChannelError) as denied:
                http_server.dispatch(method, endpoint, {"account_ids": ["10"]}, dict(self.actor, permissions={"tt_promotion_auto": True}), nav)
            self.assertEqual(denied.exception.status, 403)
        actor = dict(self.actor, permissions={"tt_promotion_channels": True})
        with patch.object(channels, "promotion_db", return_value=self.path), patch.object(channels, "public_accounts", return_value=self.source):
            self.assertEqual(http_server.dispatch("POST", "/channels/10/delete", {}, actor, nav)["updated"], 1)
            self.assertEqual(len(http_server.dispatch("GET", "/channels/candidates", {}, actor, nav)["items"]), 1)
            self.assertEqual(http_server.dispatch("POST", "/channels/add", {"account_ids": ["10"]}, actor, nav)["updated"], 1)
