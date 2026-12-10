import json
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch
from types import SimpleNamespace

from features.tt_accounts import routes
from features.tt_accounts.errors import AccountsError
from features.tt_accounts import test_accounts
from features.tt_accounts.test_accounts import ACTOR, OTHER, BINDING
from features.tt_accounts.service import AccountsApp


class DirectPostTests(unittest.TestCase):
    def setUp(self):
        base = test_accounts.AccountsTests()
        base.setUp()
        self.addCleanup(base.tearDown)
        self.env = dict(base.env, TT_DIRECT_POST_CLIENT_KEY="developer-key", TT_DIRECT_POST_CLIENT_SECRET="developer-secret")
        self.app = AccountsApp(self.env, base.client)
        self.direct = self.app.direct_post
        self.grant = {"open_id": "creator-one", "scope": "video.publish", "access_token": "private-access",
                      "refresh_token": "private-refresh", "expires_in": 86400}
        self.info = {"creator_username": "example", "max_video_post_duration_sec": 1800}
        self.api = Mock(side_effect=lambda endpoint, **kw: dict(self.grant) if endpoint == "oauth/token/" else
                        dict(self.info) if endpoint == "post/publish/creator_info/query/" else {})
        self.direct.api.call = self.api

    def state(self):
        url = self.app.authorize(ACTOR, BINDING, direct_post=True)["authorization_url"]
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["client_key"], ["developer-key"])
        self.assertEqual(query["scope"], ["video.publish"])
        return query["state"][0]

    def finish(self, state):
        return self.app.callback({"state": [state], "code": ["sample"]}, BINDING)

    def test_real_route_contract_and_isolation(self):
        state = self.state()
        with self.assertRaises(AccountsError):
            self.app.callback({"state": [state], "code": ["sample"]}, "different-browser")
        self.api.assert_not_called()
        self.assertEqual(self.finish(state), "direct_post_success")
        with self.assertRaises(AccountsError):
            self.finish(state)
        [row] = self.direct.list_accounts(ACTOR)
        self.assertEqual((row["username"], row["max_seconds"]), ("example", 1800))
        self.assertNotIn("private-access", json.dumps(row))
        self.assertNotIn("private-access", self.direct.get(ACTOR,row["id"])["token"])
        self.assertEqual(self.app.accounts(ACTOR)["items"], [])
        self.assertEqual(self.direct.list_accounts(OTHER), [])
        with self.assertRaises(AccountsError):
            self.direct.verify(OTHER, row["id"])
        self.assertEqual([c.args[0] for c in self.api.call_args_list], ["oauth/token/", "post/publish/creator_info/query/"])
        self.assertEqual(self.api.call_args_list[-1].kwargs["token"], "private-access")

    def test_error_clears_limit_and_valid_grant_can_query_again(self):
        self.info.pop("max_video_post_duration_sec")
        self.assertEqual(self.finish(self.state()), "direct_post_pending")
        [row] = self.direct.list_accounts(ACTOR)
        self.assertIsNone(row["max_seconds"])
        self.info["max_video_post_duration_sec"] = 600
        self.assertEqual(self.direct.verify(ACTOR, row["id"])["max_seconds"], 600)
        self.info.clear()
        with self.assertRaises(AccountsError):
            self.direct.verify(ACTOR, row["id"])
        self.assertIsNone(self.direct.list_accounts(ACTOR)[0]["max_seconds"])

    def test_rotation_persisted_before_creator_query_and_revoke(self):
        self.finish(self.state())
        [row] = self.direct.list_accounts(ACTOR)
        with self.app.db() as db:
            db.execute("UPDATE direct_post_grants SET expires=?", (time.time(),))
        self.grant.update(access_token="rotated-access", refresh_token="rotated-refresh")
        self.direct.verify(ACTOR, row["id"])
        self.assertEqual(self.api.call_args_list[-2].kwargs["form"]["refresh_token"], "private-refresh")
        self.direct.disconnect(ACTOR, row["id"])
        self.assertEqual(self.api.call_args.kwargs["form"]["token"], "rotated-access")
        self.assertEqual(self.direct.list_accounts(ACTOR), [])

    def test_unconfigured_and_denied_scope_do_not_enable_direct_post(self):
        with self.assertRaises(AccountsError):
            AccountsApp(dict(self.env,TT_DIRECT_POST_CLIENT_SECRET="")).authorize(ACTOR,BINDING,direct_post=True)
        self.grant["scope"] = "user.info.basic"
        with self.assertRaises(AccountsError):
            self.finish(self.state())
        self.assertEqual(self.direct.list_accounts(ACTOR), [])

    def test_bridge_authorization_and_query_are_owner_scoped(self):
        handler = SimpleNamespace(command="POST", headers={}, _require_cookie_module=lambda key:key == "tt_accounts",
                                  _require_same_origin_json=lambda:True, _session=lambda:dict(ACTOR))
        app = {"json_response":Mock(), "append_audit_log":Mock()}
        with patch.object(routes, "call", return_value={}) as call:
            routes.dispatch(handler, urlsplit("/api/tt-accounts/direct-post/authorize"), app)
            self.assertEqual(call.call_args.args[0], "direct-post-authorize")
            self.assertIn("binding", call.call_args.args[1])
            aid = "dp_" + "1" * 24
            url = urlsplit("/api/tt-accounts/direct-post/" + aid + "/verify")
            routes.dispatch(handler, url, app)
            call.assert_called_with("direct-post-verify", {"actor": ACTOR, "account_id": aid})
            handler._require_same_origin_json = lambda:False
            routes.dispatch(handler, url, app)
            self.assertEqual(call.call_count, 2)
