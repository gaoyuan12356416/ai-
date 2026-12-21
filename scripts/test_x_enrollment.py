"""Private enrollment must never grant a general account session."""
import contextlib
import io
import json
import os
import socket
import stat
import unittest
import urllib.parse
from unittest import mock

from features.x_accounts import enrollment as en, oauth_service as owner
from scripts import test_x_accounts, x_enroll, x_enrollment_service as listener


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_x_accounts.XAccountsTestCase()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        patch = mock.patch.object(en, "pending", en.Pending())
        patch.start()
        self.addCleanup(patch.stop)
        existing = mock.patch.object(owner, "EXISTING_STORAGE_ONLY", True)
        existing.start()
        self.addCleanup(existing.stop)

    def issue(self, handle="Example_1"):
        response = en.issue_for_peer(owner, 0, {"username": handle})
        self.assertEqual(set(response), {"authorization_url", "expires_at"})
        url = response["authorization_url"]
        self.assertIn("https://x.com/i/oauth2/authorize?", x_enroll.launch_page(url, handle))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertNotIn("code_verifier", query)
        state = query["state"][0]
        self.assertTrue(en.is_enrollment(state))
        self.assertNotIn(state, en.pending._states)
        return state

    def redeem(self, state, name="example_1", scope=None):
        token = dict(access_token="fixture-access", refresh_token="fixture-refresh",
                     expires_in=7200, scope=scope or " ".join(owner.SCOPES))
        user = {"data": {"id": "123456789", "username": name, "name": "Test"}}
        with mock.patch.object(owner, "token_request", return_value=token), \
                mock.patch.object(owner, "user_request", return_value=user):
            return owner.complete_authorization("mock-code", state)

    def test_restrict_peer_and_input(self):
        self.assertEqual(en.issue_for_peer(owner, 1001, {"username": "a"})["error"],
                         "local_operator_required")
        for body in ({"username": "a", "role": "admin"}, {"username": "../a"},
                     {"username": ["a"]}, {"username": "a,b"}, {"username": "x" * 16}, {}):
            self.assertEqual(en.issue_for_peer(owner, 0, body)["error"], "invalid_request")
        with self.assertRaises(ValueError):
            x_enroll.launch_page("https://x.com.example.org/i/oauth2/authorize", "a")
        self.assertFalse(en.pending._states)

    def test_pending_one_time_replaced_expired_and_isolated(self):
        first, second, third = self.issue(), self.issue(), self.issue("Other")
        with self.assertRaises(owner.ServiceError):
            owner.consume_state(first)
        self.assertEqual(owner.consume_state(second)["enrollment_target"], "example_1")
        with self.assertRaises(owner.ServiceError):
            owner.consume_state(second)
        with mock.patch.object(owner, "now_epoch", return_value=owner.now_epoch()+600):
            with self.assertRaises(owner.ServiceError):
                owner.consume_state(third)
        with contextlib.closing(owner.db_connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM x_oauth_state").fetchone()[0], 0)

    def test_special_principal_has_no_read_write_or_approval(self):
        for actor in (en.principal(), dict(en.principal(), role="admin", x_platform_access=True),
                      dict(self.fixture.owner, role=en.ROLE)):
            for method, args in ((owner.create_authorization, (actor,)), (owner.list_accounts, (actor,)),
                                 (owner.list_accounts, (actor, "all")),
                                 (owner.set_account_publish_approval, (1, True, actor)),
                                 (owner.delete_account, (1, actor)), (owner.logout_account, (1, actor))):
                with self.assertRaises(owner.ServiceError) as exc:
                    method(*args)
                self.assertEqual(exc.exception.status, 403)
            with self.assertRaises(owner.ServiceError) as exc:
                with owner.publish_credentials(1, actor):
                    self.fail()
            self.assertEqual(exc.exception.status, 403)

    def test_new_only_audited_and_not_publishable(self):
        state = self.issue()
        item = self.redeem(state)
        self.assertEqual(item["status"], "active")
        self.assertFalse(item["publish_approved"] or item["publish_eligible"])
        self.assertNotIn("fixture-access", json.dumps(item))
        self.assertEqual(owner.list_accounts(self.fixture.owner)["total"], 0)
        with self.assertRaises(owner.ServiceError) as exc:
            with owner.publish_credentials(item["id"], self.fixture.admin, "all"):
                self.fail()
        self.assertEqual(exc.exception.code, "x_account_publish_not_approved")
        with contextlib.closing(owner.db_connect()) as db:
            row = db.execute("SELECT owner_tenant_key, owner_user_id FROM x_authorized_account").fetchone()
            self.assertEqual(tuple(row), (en.TENANT, en.principal()["user_id"]))
            events = db.execute("SELECT outcome FROM x_oauth_event WHERE actor_tenant_key=? ORDER BY id",
                                (en.TENANT,)).fetchall()
            self.assertEqual([e[0] for e in events], ["started", "completed"])
        with self.assertRaises(owner.ServiceError):
            self.redeem(state)

    def test_reject_other_account_and_partial_grant(self):
        for name, scope, code in (("other", None, "x_enrollment_mismatch"),
                                  ("example_1", "users.read", "x_enrollment_incomplete")):
            state = self.issue()
            with self.assertRaises(owner.ServiceError) as exc:
                self.redeem(state, name, scope)
            self.assertEqual(exc.exception.code, code)
            self.assertFalse(owner.token_path("123456789").exists())
            self.assertEqual(owner.list_accounts(self.fixture.admin, "all")["total"], 0)

    def test_renamed_account_and_duplicate_are_not_replaced(self):
        state = self.issue()
        self.fixture.complete(username="Original")
        before = owner.token_path("123456789").read_bytes()
        self.assertEqual(en.issue_for_peer(owner, 0, {"username": "original"})["error"],
                         "x_already_enrolled")
        with self.assertRaises(owner.ServiceError) as exc:
            self.redeem(state)
        self.assertEqual(exc.exception.code, "x_already_enrolled")
        self.assertEqual(before, owner.token_path("123456789").read_bytes())
        previous = owner.list_accounts(self.fixture.owner)["items"][0]
        self.assertEqual(previous["username"], "Original")
        self.assertTrue(previous["publish_approved"])

    def test_handle_registered_while_consent_pending(self):
        pending = self.issue()
        self.fixture.complete(x_user_id="888", username="example_1")
        with self.assertRaises(owner.ServiceError) as exc:
            self.redeem(pending)
        self.assertEqual(exc.exception.code, "x_already_enrolled")
        self.assertFalse(owner.token_path("123456789").exists())
        self.assertEqual(owner.list_accounts(self.fixture.admin, "all")["total"], 1)

    def test_denial_sanitized_and_has_no_redirect_or_session(self):
        state = self.issue()
        handler = mock.Mock()
        handler.path = "/callback?error=access_denied&state=" + state
        handler.wfile = io.BytesIO()
        listener.Callback.do_GET(handler)
        page = handler.wfile.getvalue().decode()
        self.assertIn("已取消", page)
        self.assertNotIn(state, page)
        handler.send_redirect.assert_not_called()
        self.assertNotIn("set-cookie", str(handler.send_header.call_args_list).lower())
        with self.assertRaises(owner.ServiceError):
            owner.consume_state(state)

    def test_listener_rejects_admin_routes_and_ordinary_states(self):
        _, normal = self.fixture.new_state()
        dedicated = self.issue()
        handler = mock.Mock()
        for path in ("/internal/config", "/internal/accounts", "/callback?state=" + normal,
                     "/callback?state=" + dedicated + "&state=" + normal,
                     "/callback?state=" + dedicated + "&code=a&code=b"):
            handler.path = path
            listener.Callback.do_GET(handler)
            handler.send_text.assert_called_with(404, "not found\n")
        listener.Callback.do_POST(handler)
        handler.send_text.assert_called_with(404, "not found\n")
        self.assertEqual(owner.consume_state(normal)["actor_user_id"], "u-1")
        self.assertEqual(owner.consume_state(dedicated)["enrollment_target"], "example_1")

    def test_existing_token_file_race_and_failed_commit(self):
        path = owner.token_path("123456789")
        path.write_bytes(b"original")
        with self.assertRaises(owner.ServiceError):
            with en.new_token(owner, path, {"new": True}):
                self.fail()
        self.assertEqual(path.read_bytes(), b"original")
        other = owner.token_path("888")
        with self.assertRaises(RuntimeError):
            with en.new_token(owner, other, {"new": True}):
                self.assertTrue(other.exists())
                raise RuntimeError("db rollback")
        self.assertFalse(other.exists())
        self.assertFalse(list(owner.TOKENS_DIR.glob(".enroll-*")))

    def test_callback_success_is_sanitized(self):
        handler = mock.Mock()
        handler.wfile = io.BytesIO()
        state = self.issue()
        handler.path = "/callback?code=mock-private-code&state=" + state
        with mock.patch.object(owner, "complete_authorization") as complete:
            listener.Callback.do_GET(handler)
            complete.assert_called_once_with("mock-private-code", state)
        body = handler.wfile.getvalue().decode()
        self.assertIn("授权成功", body)
        self.assertNotIn(state, body)
        self.assertNotIn("mock-private-code", body)
        handler.send_redirect.assert_not_called()

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux peer credentials")
    def test_real_peer_permissions(self):
        issuer = en.start_local_issuer(owner)
        try:
            path = owner.DATA_DIR / en.SOCKET_NAME
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(3)
                client.connect(str(path))
                client.sendall(b'{"username":"Example_1"}\n')
                reply = json.loads(client.makefile("rb").readline())
                if os.geteuid():
                    self.assertEqual(reply, {"error": "local_operator_required"})
                else:
                    self.assertIn("authorization_url", reply)
        finally:
            issuer.shutdown()
            issuer.server_close()
