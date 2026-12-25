import json
import sqlite3
import unittest
from contextlib import contextmanager, closing
from copy import copy
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

from features.tt_accounts import test_accounts as accounts_test
from features.tt_accounts.test_accounts import ACTOR, OTHER
from features.tt_accounts.service import AccountsError
from features.tt_promotion import backend_auth


class BridgeTests(unittest.TestCase):
    start = accounts_test.AccountsTests.start
    grant = accounts_test.AccountsTests.grant
    tearDown = accounts_test.AccountsTests.tearDown

    def setUp(self):
        accounts_test.AccountsTests.setUp(self)
        self.aid = self.grant()
        self.bridge = self.app.channels
        self.identity = dict(channel_id="650", account_id=self.aid, verified_username="example", legacy_identity="old-app-id")
        self.bridge.bind("company", self.identity)
        self.body = dict(self.identity, job_id="job-1", video_url="https://socialkit-cdn.yingliang.tech/ads-ai/tt-post-prepared/aa/" + "a"*64 + ".mp4",
                         sha256="a"*64, duration=8,
                         queue=dict(privacy_level="PUBLIC_TO_EVERYONE", caption="A sample", allow_comment=True,
                                    allow_duet=False, allow_stitch=False, brand_content_toggle=False, brand_organic_toggle=False, is_aigc=False))
        self.original = self.client.call
        self.writes = 0
        self.outcome = "success"
        def call(endpoint, **kw):
            if endpoint == "business/video/settings/":
                return dict(comment_disabled=False, duet_disabled=False, stitch_disabled=False, max_video_post_duration_sec=600)
            if endpoint == "business/video/publish/":
                self.writes += 1
                self.sent = kw["body"]
                if self.outcome == "timeout":
                    raise TimeoutError()
                return {"share_id": "receipt-1"}
            if endpoint == "business/publish/status/":
                return {"status": "PUBLISH_COMPLETE", "post_ids": ["7716476509044657422"]}
            return self.original(endpoint, **kw)
        self.client.call = call

    def test_verified_identity_only_and_no_cross_tenant_binding(self):
        for tenant, overrides in (("other", {}), ("company", {"verified_username": "wrong"}), ("company", {"channel_id": "651"})):
            with self.assertRaises(AccountsError):
                self.bridge.bind(tenant, dict(self.identity, **overrides))
        self.assertEqual(self.bridge.status("other")["items"], [])
        self.assertNotIn("SECRET", json.dumps(self.bridge.status("company")))

    def test_binding_survives_reauth_owner_change_and_revocation_marks_it(self):
        self.assertTrue(self.bridge.status("company")["items"][0]["backend_authorized"])
        self.grant(OTHER)
        self.assertTrue(self.bridge.status("company")["items"][0]["backend_authorized"])
        self.app.disconnect(OTHER, self.aid)
        status = self.bridge.status("company")["items"][0]
        self.assertFalse(status["backend_authorized"])
        self.assertEqual(status["authorization_source"], "backend")

    def test_one_submit_and_original_receipt_after_restart(self):
        result = self.bridge.publish("company", self.body)
        self.assertEqual(result["publish_id"], "receipt-1")
        self.assertFalse(self.sent["post_info"]["disable_comment"])
        self.assertFalse(self.sent["post_info"]["is_brand_organic"])
        self.assertFalse(self.sent["post_info"]["is_ai_generated"])
        from features.tt_accounts.channel_bridge import ChannelBridge
        restarted = ChannelBridge(self.app)
        self.assertEqual(restarted.publish("company", self.body)["publish_id"], "receipt-1")
        self.assertEqual(self.writes, 1)
        done = restarted.reconcile("company", dict(self.body, publish_id="receipt-1"))
        self.assertEqual(done["state"], "published")
        with self.app.db() as db:
            receipts = [dict(r) for r in db.execute("SELECT * FROM channel_publish_receipts")]
        self.assertNotIn("SECRET", json.dumps(receipts))

    def test_unknown_outcome_never_resubmits_and_identity_cannot_change(self):
        self.outcome = "timeout"
        self.assertTrue(self.bridge.publish("company", self.body)["unknown_outcome"])
        self.assertTrue(self.bridge.publish("company", self.body)["unknown_outcome"])
        self.assertEqual(self.writes, 1)
        with self.assertRaises(AccountsError):
            self.bridge.publish("company", dict(self.body, queue=dict(self.body["queue"], caption="Changed")))

    def test_frozen_privacy_and_prepared_media_are_not_silently_changed(self):
        for changes in (dict(queue=dict(self.body["queue"], privacy_level="SELF_ONLY")), dict(sha256="b"*64)):
            with self.assertRaises(AccountsError):
                self.bridge.publish("company", dict(self.body, **changes))
        self.assertEqual(self.writes, 0)

class RoutingTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "promotion.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE tt_auto_task(id INTEGER,run_id INTEGER,account_id TEXT);
                CREATE TABLE ttp_slot(native_run_id INTEGER,job_id INTEGER,account_id TEXT);
                CREATE TABLE ttp_job(id INTEGER,tenant TEXT);
                INSERT INTO ttp_job VALUES(1,'company');
                INSERT INTO ttp_slot VALUES(1,1,'650');
                INSERT INTO tt_auto_task VALUES(1,1,'650');
            """)
        self.bound = {"650": dict(channel_id="650", account_id="tt_new", username="example", backend_authorized=True,
                                  authorization_source="backend", authorization_status="authorized")}
        backend_auth.initialize(self.path)

    def task(self, id):
        return SimpleNamespace(id=id, run_id=1, account_id="650")

    def test_existing_tasks_keep_original_credentials_and_new_tasks_pin_new_app(self):
        with patch.object(backend_auth, "metadata", return_value=(self.bound, "")):
            self.assertEqual(backend_auth.route_for_task(self.path, self.task(1))["provider"], "legacy")
            self.assertEqual(backend_auth.route_for_task(self.path, self.task(2))["provider"], "backend")
        with patch.object(backend_auth, "metadata", return_value=({}, "")):
            self.assertEqual(backend_auth.route_for_task(self.path, self.task(2))["provider"], "backend")

    def test_backend_transport_never_loads_legacy_token_in_copied_executor(self):
        @dataclass
        class Route:
            gpu_client: object
        class OldSource:
            @contextmanager
            def publish_credentials(self, aid):
                raise AssertionError("old token was loaded")
                yield
        class Executor:
            account_source = OldSource()
            def _video_route_for_task(self, task):
                return Route(object())
        wrapped = backend_auth.wrap_executor(Executor(), self.path)
        phase = copy(wrapped)
        with patch.object(backend_auth, "metadata", return_value=(self.bound, "")), patch.object(backend_auth, "request", return_value={}) as api:
            task = self.task(2)
            gpu = phase._video_route_for_task(task).gpu_client
            with phase.account_source.publish_credentials("650") as credentials:
                gpu.creator_info(job_id="job", source_account_id="650", access_token=credentials.reveal_access_token())
            self.assertEqual(api.call_args.kwargs["account_id"], "tt_new")

    def test_pending_marker_clears_from_verified_binding_and_returns_when_revoked(self):
        self.assertEqual(backend_auth.fields()["authorization_status"], "pending")
        self.assertTrue(backend_auth.fields(self.bound["650"])["backend_authorized"])
        revoked = dict(self.bound["650"], backend_authorized=False, authorization_status="reauth_required")
        self.assertEqual(backend_auth.fields(revoked)["authorization_status"], "reauth_required")
        self.assertIsNone(backend_auth.fields(error="unavailable")["backend_authorized"])

    def test_matching_uses_live_identity_and_preserves_removed_channel_membership(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE ttp_public_receipt(account_id TEXT,creator_username TEXT);
                CREATE TABLE promotion_channel_directory(tenant TEXT,account_ids_json TEXT);
                CREATE TABLE promotion_channel_setting(tenant TEXT,account_id TEXT,enabled INTEGER);
                INSERT INTO promotion_channel_directory VALUES('company','[]');
                INSERT INTO promotion_channel_setting VALUES('company','650',0);
                INSERT INTO ttp_public_receipt VALUES('650','example');
            """)
        facts = {"items": [dict(account_id="650", username="legacy-open-id", display_name="Same nickname", publish_eligible=True)]}
        status = {"items": [], "unbound": [dict(id="tt_new", username="example", display_name="Same nickname")]}
        with patch("features.tt_promotion.channels._accounts_request", return_value={"item": {"creator_username": "different"}}), \
                patch.object(backend_auth, "request", return_value={"items": []}) as api:
            backend_auth.synchronize("company", self.path, facts, status)
            self.assertNotIn("bind", [c.args[0] for c in api.call_args_list])
        with patch("features.tt_promotion.channels._accounts_request", return_value={"item": {"creator_username": "example"}}), \
                patch.object(backend_auth, "request", return_value={"items": []}) as api:
            backend_auth.synchronize("company", self.path, facts, status)
            bound = next(c for c in api.call_args_list if c.args[0] == "bind")
            self.assertEqual(bound.kwargs["channel_id"], "650")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT account_ids_json FROM promotion_channel_directory").fetchone()[0], "[]")
            self.assertEqual(db.execute("SELECT enabled FROM promotion_channel_setting").fetchone()[0], 0)


class DirectoryRegistrationTests(unittest.TestCase):
    setUp = accounts_test.AccountsTests.setUp
    tearDown = accounts_test.AccountsTests.tearDown
    start = accounts_test.AccountsTests.start
    grant = accounts_test.AccountsTests.grant

    def test_oauth_removal_survives_reauthorization_until_manual_add(self):
        from pathlib import Path
        from features.tt_promotion import channels
        aid = self.grant()
        tenant = ACTOR["tenant_key"]
        path = Path(self.tmp.name) / "promotion.sqlite3"
        facts = {"items": [], "account_source_available": True}
        channels.initialize(path)
        channels.directory_ids(ACTOR, facts, path)
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE ttp_public_receipt(account_id TEXT,creator_username TEXT)")
        def api(action, tenant, **body):
            return self.app.channels.dispatch("/internal/channels/" + action, dict(body, tenant=tenant))
        with patch.object(backend_auth, "request", side_effect=api), patch.object(backend_auth, "legacy_identities", return_value={}), \
                patch("features.tt_promotion.profiles.profiles_for_accounts", return_value={"meta": {}, "accounts": {}}):
            backend_auth.synchronize(tenant, path, facts, api("status", tenant))
            status = api("status", tenant)
            row, = status["items"]
            cid = row["channel_id"]
            self.assertEqual(api("register", tenant, account_id=aid, verified_username="example")["channel_id"], cid)
            self.assertEqual(api("status", "another-tenant")["items"], [])
            listing = channels.channel_data(ACTOR, facts=facts, path=path, with_handoff=False)["items"]
            self.assertEqual([(r["account_id"], r["username"], r["nickname"]) for r in listing],
                             [(cid, "example", "Example <Test>")])
            self.assertTrue(listing[0]["auth_eligible"])
            self.assertFalse(listing[0]["policy_configured"])
            self.assertEqual(channels.creator_info(cid, facts, ACTOR, path)["creator_username"], "example")
            task = SimpleNamespace(account_id=cid, prepared_media_url="sample", prepared_output_sha256="hash",
                                   prepared_duration_sec=8)
            transport = backend_auth.BusinessGPU(None, dict(tenant=tenant, account_id=aid), task)
            args = dict(source_account_id=cid, job_id="fixture", queue={})
            with patch.object(channels, "public_accounts", return_value=facts), patch.object(transport, "call", return_value={"publish_id": "fixture"}):
                self.assertEqual(transport.publish(**args)["publish_id"], "fixture")
                with patch.object(backend_auth, "legacy_identities", return_value={"655": {"username": "example"}}):
                    with self.assertRaisesRegex(Exception, "频道当前不允许发布"):
                        transport.publish(**args)
            settings = {"account_ids": [cid], "settings": {"drama_language": "es"}}
            self.assertEqual(channels.save_settings(ACTOR, settings, facts, path)["updated"], 1)
            channels.change_membership(ACTOR, {"account_ids": [cid]}, remove=True, facts=facts, path=path)
            self.assertEqual(channels.channel_data(ACTOR, facts=facts, path=path, with_handoff=False)["items"], [])
            self.assertEqual(channels.add_candidates(ACTOR, facts, path)["items"][0]["account_id"], cid)
            self.grant()
            self.assertEqual(channels.channel_data(ACTOR, facts=facts, path=path, with_handoff=False)["items"], [])
            candidate, = channels.add_candidates(ACTOR, facts, path)["items"]
            self.assertEqual((candidate["account_id"], candidate["paused"]), (cid, True))
            self.assertEqual(channels.change_membership(ACTOR, {"account_ids": [cid]}, facts=facts, path=path)["updated"], 1)
            listing = channels.channel_data(ACTOR, facts=facts, path=path, with_handoff=False)["items"]
            self.assertEqual([(r["account_id"], r["language"], r["enabled"]) for r in listing], [(cid, "es", False)])
            self.app.disconnect(ACTOR, aid)
            self.assertFalse(channels.channel_data(ACTOR, facts=facts, path=path, with_handoff=False)["items"][0]["auth_eligible"])

    def test_grant_without_publish_permission_is_visible_and_cannot_publish(self):
        self.client.scopes = "user.info.basic,user.info.username"
        aid = self.grant()
        tenant = ACTOR["tenant_key"]
        self.app.channels.register(tenant, dict(account_id=aid, verified_username="example"))
        row, = self.app.channels.status(tenant)["items"]
        self.assertTrue(row["directory_authorized"])
        self.assertFalse(row["backend_authorized"])
        with self.assertRaises(AccountsError):
            self.app.channels.creator(tenant, {"account_id": aid, "channel_id": row["channel_id"]})


if __name__ == "__main__":
    unittest.main()
