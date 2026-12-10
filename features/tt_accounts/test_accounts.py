import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from cryptography.fernet import Fernet
from features.tt_accounts import routes
from features.tt_accounts.service import AccountsApp, AccountsError

ACTOR = {"tenant_key": "company", "user_id": "owner", "name": "Owner"}
OTHER = {"tenant_key": "company", "user_id": "other", "name": "Other"}
BINDING = "browser_" + "a" * 40


class FakeTikTok:
    def __init__(self):
        self.calls, self.fail, self.open_id = [], "", "account-open-id"
        self.scopes = "user.info.basic,user.info.username,video.publish"

    def call(self, endpoint, body=None, token=None, params=None):
        self.calls.append((endpoint, body, params))
        if self.fail == endpoint:
            raise AccountsError("tiktok_api_error", "upstream failure", 502, "request-123", "40001")
        if endpoint in {"tt_user/oauth2/token/", "tt_user/oauth2/refresh_token/"}:
            return {"open_id": self.open_id, "access_token": "SECRET-ACCESS", "refresh_token": "SECRET-REFRESH",
                    "expires_in": 86400, "refresh_token_expires_in": 31536000, "scope": self.scopes}
        if endpoint == "business/get/":
            return {"display_name": "Example <Test>", "username": "example"}
        return {}


class AccountsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = FakeTikTok()
        callback = "https://ai.yingliangads.com/tt-oauth/callback"
        self.env = {"TT_ACCOUNTS_CLIENT_ID": "app-id", "TT_ACCOUNTS_CLIENT_SECRET": "app-secret",
                    "TT_ACCOUNTS_INTERNAL_TOKEN": "internal-secret", "TT_ACCOUNTS_REDIRECT_URI": callback,
                    "TT_ACCOUNTS_ENCRYPTION_KEY": Fernet.generate_key().decode(), "TT_ACCOUNTS_DATA_DIR": self.tmp.name,
                    "TT_ACCOUNTS_AUTHORIZATION_URL": "https://www.tiktok.com/v2/auth/authorize?client_key=app-id&scope=user.info.basic,video.publish&response_type=code&redirect_uri=" + callback}
        self.app = AccountsApp(self.env, self.client)

    def test_follower_notice_only_for_successful_oauth_identity(self):
        with patch.object(self.app, "notify_channels") as notice:
            self.assertEqual(self.app.callback({"state": [self.start()], "error": ["access_denied"]}, BINDING), "declined")
            notice.assert_not_called()
            aid = self.grant()
            notice.assert_called_once_with(ACTOR["tenant_key"], "example")
            notice.reset_mock()
            self.app.verify(ACTOR, aid)
            notice.assert_called_once_with(ACTOR["tenant_key"], "")
            notice.reset_mock()
            self.client.fail = "business/video/settings/"
            self.grant()
            notice.assert_called_once_with(ACTOR["tenant_key"], "example")

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, actor=ACTOR):
        url = self.app.authorize(actor, BINDING)["authorization_url"]
        return parse_qs(urlsplit(url).query)["state"][0]

    def grant(self, actor=ACTOR):
        self.assertEqual(self.app.callback({"state": [self.start(actor)], "auth_code": ["auth-code"]}, BINDING), "success")
        return self.app.accounts(actor)["items"][0]["id"]

    def test_authorization_has_official_redirect_and_bound_once_state(self):
        state = self.start()
        self.assertTrue(state.startswith("tta_"))
        with self.assertRaises(AccountsError):
            self.app.callback({"state": [state], "auth_code": ["code"]}, "another-browser")
        self.assertEqual(self.client.calls, [])
        self.app.callback({"state": [state], "auth_code": ["code"]}, BINDING)
        before = len(self.client.calls)
        with self.assertRaises(AccountsError):
            self.app.callback({"state": [state], "auth_code": ["code"]}, BINDING)
        self.assertEqual(len(self.client.calls), before)
        self.assertEqual(self.client.calls[0][1]["redirect_uri"], self.env["TT_ACCOUNTS_REDIRECT_URI"])

    def test_cancel_and_expired_state_do_not_exchange_or_add_accounts(self):
        self.assertEqual(self.app.callback({"state": [self.start()], "error": ["access_denied"]}, BINDING), "declined")
        state = self.start()
        with self.app.db() as db:
            db.execute("UPDATE oauth_states SET expires=0")
        with self.assertRaises(AccountsError):
            self.app.callback({"state": [state], "code": ["code"]}, BINDING)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.app.accounts(ACTOR)["items"], [])

    def test_conflicting_codes_and_repeated_state_parameters_rejected(self):
        for params in ({"state":[self.start()], "auth_code":["a"], "code":["b"]}, {"state":[self.start(), "other"], "code":["a"]}):
            with self.assertRaises(AccountsError):
                self.app.callback(params, BINDING)
        self.assertEqual(self.client.calls, [])

    def test_accounts_persist_across_service_restart_and_never_expose_tokens(self):
        aid = self.grant()
        other_instance = AccountsApp(self.env, self.client)
        data = other_instance.accounts(ACTOR)
        self.assertEqual(data["items"][0]["id"], aid)
        serialized = json.dumps(data)
        for secret in ("SECRET-ACCESS", "SECRET-REFRESH", "account-open-id", "app-secret"):
            self.assertNotIn(secret, serialized)
        row = self.app.account(ACTOR, aid)
        self.assertNotIn("SECRET-ACCESS", row["token"])
        self.assertEqual(json.loads(self.app.cipher.decrypt(row["token"].encode()))["access_token"], "SECRET-ACCESS")

    def test_personal_access_requires_exact_tenant_and_owner_even_admin(self):
        aid = self.grant()
        for other in (OTHER, {**ACTOR, "tenant_key":"different"}, {**OTHER, "role":"admin"}):
            self.assertEqual(self.app.accounts(other)["items"], [])
            for action in (self.app.verify, self.app.disconnect):
                with self.assertRaises(AccountsError) as exc:
                    action(other, aid)
                self.assertEqual(exc.exception.status, 404)

    def test_reauthorization_keeps_id_and_first_timestamp_and_transfers_owner(self):
        aid = self.grant()
        first = self.app.account(ACTOR, aid)["first_authorized"]
        self.assertEqual(self.grant(OTHER), aid)
        self.assertEqual(self.app.accounts(ACTOR)["items"], [])
        row = self.app.account(OTHER, aid)
        self.assertEqual(row["first_authorized"], first)
        with self.app.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE event LIKE 'ownership_transferred_%'").fetchone()[0], 2)

    def test_failed_exchange_does_not_transfer_existing_account(self):
        aid = self.grant()
        self.client.fail = "tt_user/oauth2/token/"
        with self.assertRaises(AccountsError):
            self.grant(OTHER)
        self.assertEqual(self.app.account(ACTOR, aid)["user_id"], ACTOR["user_id"])

    def test_optional_profile_failure_preserves_grant_and_is_visible(self):
        self.client.fail = "business/get/"
        aid = self.grant()
        row = self.app.accounts(ACTOR)["items"][0]
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["request_id"], "request-123")
        self.assertTrue(self.app.account(ACTOR, aid)["token"])
        self.client.fail = ""
        self.app.verify(ACTOR, aid)
        self.assertEqual(self.app.accounts(ACTOR)["items"][0]["status"], "active")

    def test_refresh_identity_checked_and_rotated_grant_persisted(self):
        aid = self.grant()
        with self.app.db() as db:
            db.execute("UPDATE accounts SET access_expires=0")
        self.client.open_id = "unexpected-account"
        with self.assertRaises(AccountsError) as exc:
            self.app.verify(ACTOR, aid)
        self.assertEqual(exc.exception.code, "identity_mismatch")
        self.assertEqual(self.app.account(ACTOR, aid)["open_id"], "account-open-id")
        self.client.open_id = "account-open-id"
        self.app.verify(ACTOR, aid)
        self.assertGreater(self.app.account(ACTOR, aid)["access_expires"], time.time())

    def test_failed_revoke_retains_credentials_and_confirmed_revoke_clears(self):
        aid = self.grant()
        self.client.fail = "tt_user/oauth2/revoke/"
        with self.assertRaises(AccountsError):
            self.app.disconnect(ACTOR, aid)
        self.assertTrue(self.app.account(ACTOR, aid)["token"])
        self.client.fail = ""
        self.app.disconnect(ACTOR, aid)
        row = self.app.account(ACTOR, aid)
        self.assertIsNone(row["token"])
        self.assertTrue(row["disconnected"])
        self.assertEqual(self.grant(), aid)

    def test_missing_publish_scope_is_visible_and_never_requests_settings(self):
        self.client.scopes = "user.info.basic"
        self.grant()
        self.assertEqual(self.app.accounts(ACTOR)["items"][0]["status"], "scope_missing")
        self.assertNotIn("business/video/settings/", [call[0] for call in self.client.calls])


class RouteTests(unittest.TestCase):
    def test_cookie_module_and_same_origin_gates_and_trusted_actor(self):
        responses = []
        handler = SimpleNamespace(command="POST", headers={},
            _require_cookie_module=lambda key:key == "tt_accounts", _require_same_origin_json=lambda:True,
            _session=lambda:dict(ACTOR))
        app = {"json_response": lambda h,s,p,**kw:responses.append((s,p,kw)), "append_audit_log":lambda *args:None}
        with patch.object(routes, "call", return_value={"authorization_url":"official-url"}) as call:
            routes.dispatch(handler, urlsplit("/api/tt-accounts/authorize"), app)
            sent = call.call_args.args[1]
            self.assertEqual(sent["actor"], ACTOR)
            cookie = responses[-1][2]["extra_headers"]["Set-Cookie"]
            self.assertIn("HttpOnly; Secure; SameSite=Lax", cookie)
            handler._require_same_origin_json = lambda:False
            routes.dispatch(handler, urlsplit("/api/tt-accounts/authorize"), app)
            self.assertEqual(call.call_count, 1)
            handler._require_cookie_module = lambda key:False
            routes.dispatch(handler, urlsplit("/api/tt-accounts/authorize"), app)
            self.assertEqual(call.call_count, 1)

    def test_api_token_never_accepted_even_if_permission_helper_allows_it(self):
        responses=[]
        handler=SimpleNamespace(command="GET", headers={},_require_cookie_module=lambda key:True,
            _session=lambda:{**ACTOR, "auth_type":"api_token"})
        app={"json_response":lambda h,s,p,**kw:responses.append((s,p))}
        with patch.object(routes, "call") as call:
            routes.dispatch(handler, urlsplit("/api/tt-accounts"), app)
            call.assert_not_called()
        self.assertEqual(responses[0][0], 403)

    def test_integration_preserves_source_and_is_idempotent(self):
        root = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("integrate", root / "ops/tt-accounts/integrate.py")
        integration = importlib.util.module_from_spec(spec); spec.loader.exec_module(integration)
        for filename, transform in integration.TRANSFORMS.items():
            value = (root / filename).read_text(encoding="utf-8")
            self.assertEqual(transform(transform(value)), transform(value))
        source=(root / "app.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('from features.tt_accounts.routes import dispatch'), 2)


if __name__ == "__main__":
    unittest.main()
