import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode, parse_qs, urlsplit

from cryptography.fernet import Fernet
from test_review import m, FakeTikTok


class IntegrationTikTok(FakeTikTok):
    outcome = "success"
    status = "PUBLISH_COMPLETE"
    post_ids = ["7712345678901234567"]
    def call(self, endpoint, **kwargs):
        if endpoint == "tt_user/oauth2/token/":
            result = super().call(endpoint, **kwargs)
            result["scope"] += ",user.info.username"
            return result
        if endpoint == "business/get/":
            return {**super().call(endpoint, **kwargs), "username": "yingliang_test"}
        if endpoint == "business/video/publish/":
            self.calls.append((endpoint, kwargs))
            if self.outcome == "timeout":
                raise m.ReviewError("tiktok_connection_error", "Connection interrupted", 502)
            if self.outcome == "reject":
                raise m.ReviewError("tiktok_api_error", "Rejected", 502, "platform-log-1", "40001")
            if self.outcome == "missing_id":
                return {"_request_id": "platform-log-2"}
            return {"share_id": "v_pub_url~test-1", "_request_id": "platform-log-1"}
        if endpoint == "business/publish/status/":
            self.calls.append((endpoint, kwargs))
            return {"status": self.status, "post_ids": self.post_ids, "reason": "test_failure" if self.status == "FAILED" else ""}
        return super().call(endpoint, **kwargs)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = IntegrationTikTok()
        origin = "http://127.0.0.1:8897"
        callback = origin + "/tt-oauth/callback"
        self.env = {"REVIEW_ORIGIN": origin, "REVIEW_DATA_DIR": self.tmp.name,
                    "REVIEW_PASSWORD_HASH": m.password_hash("review-password"), "REVIEW_ENCRYPTION_KEY": Fernet.generate_key().decode(),
                    "TT_REVIEW_CLIENT_ID": "test-id", "TT_REVIEW_CLIENT_SECRET": "test-secret",
                    "TT_REVIEW_REDIRECT_URI": callback,
                    "TT_REVIEW_AUTHORIZATION_URL": "https://www.tiktok.com/v2/auth/authorize?" + urlencode({"client_key": "test-id", "redirect_uri": callback}),
                    "TT_TEST_INVITE_HASH": m.digest("private-invitation"), "TT_TEST_INVITE_EXPIRES": str(time.time() + 3600)}
        self.app = m.ReviewApp(self.env, self.client)
        Path(self.tmp.name, "url-property.json").write_text(json.dumps({"url": origin + m.BASE + "/", "property_status": 1, "app_id": "test-id"}))
        self.token, _ = self.app.test_login("private-invitation")
        # Publisher internals remain tested through an operator fixture only. Public
        # invitations and the account page now issue account_authorizer sessions.
        with self.app.db() as db:
            db.execute("UPDATE session_roles SET role='integration_tester' WHERE session_id=?", (m.digest(self.token),))
        self.session = self.app.session(self.token)
        self.sid = self.session["id"]
        self.aid = self.connect(self.sid)

    def tearDown(self):
        self.tmp.cleanup()

    def connect(self, sid, code_key="auth_code"):
        result = self.app.authorize(sid, "live")
        state = parse_qs(urlsplit(result["url"]).query)["state"][0]
        self.app.live_callback(sid, {"state": [state], code_key: ["one-time-code"]})
        with self.app.db() as db:
            return db.execute("SELECT id FROM accounts WHERE session_id=? ORDER BY rowid DESC LIMIT 1", (sid,)).fetchone()[0]

    def body(self, **changes):
        return {"account_id": self.aid, "material_id": "review-sample-v1", "caption": "[TEST] Original review sample",
                "operation_id": "operation-1234567890", "confirmed_account": "@yingliang_test",
                "rights_confirmed": True, "consent": True, "test_account_confirmed": True,
                "disable_comment": True, "disable_duet": True, "disable_stitch": True, **changes}

    def publish_count(self):
        return sum(e == "business/video/publish/" for e, _ in self.client.calls)

    def test_invitation_role_callback_and_secret_isolation(self):
        self.assertEqual(self.session["role"], "integration_tester")
        self.assertTrue(self.app.snapshot(self.session)["config"]["live_publishing"])
        for invite in ("bad", "", "a" * 257):
            with self.assertRaises(m.ReviewError):
                self.app.test_login(invite)
        self.app.invite_expires = 0
        with self.assertRaises(m.ReviewError): self.app.test_login("private-invitation")
        with self.assertRaises(m.ReviewError): self.app.publish_live(self.sid, self.body())
        self.assertEqual(self.publish_count(), 0)
        snapshot = json.dumps(self.app.snapshot(self.session))
        self.assertNotIn("secret-test-token", snapshot)
        self.assertNotIn("review-open-id", snapshot)
        self.assertNotIn(b"secret-test-token", self.app.db_path.read_bytes())
        self.assertEqual(self.client.calls[0][1]["body"]["redirect_uri"], self.env["TT_REVIEW_REDIRECT_URI"])
        self.connect(self.sid, "code")

    def test_reviewer_cannot_publish_and_cross_session_cannot_access(self):
        token, _ = self.app.login("tiktok-reviewer", "review-password", "ip")
        reviewer = self.app.session(token)
        with self.assertRaises(m.ReviewError) as exc: self.app.publish_live(reviewer["id"], self.body())
        self.assertEqual(exc.exception.code, "test_access_required")
        token, _ = self.app.test_login("private-invitation")
        other = self.app.session(token)
        with self.assertRaises(m.ReviewError): self.app.publish_live(other["id"], self.body())
        post = self.app.publish_live(self.sid, self.body())
        with self.assertRaises(m.ReviewError): self.app.refresh_live_post(other["id"], post["id"])
        self.assertEqual(self.app.snapshot(other)["accounts"], [])

    def test_permissions_material_and_explicit_target_confirmation(self):
        for change in ({"consent": False}, {"test_account_confirmed": False}, {"rights_confirmed": False},
                       {"confirmed_account": "@someone_else"}, {"material_id": "production-media"}, {"caption": "missing test label"}):
            with self.assertRaises(m.ReviewError): self.app.publish_live(self.sid, self.body(**change))
        self.assertEqual(self.publish_count(), 0)
        with self.app.db() as db: db.execute("UPDATE accounts SET scopes='[\"user.info.basic\"]'")
        with self.assertRaises(m.ReviewError): self.app.publish_live(self.sid, self.body())
        self.assertEqual(self.publish_count(), 0)

    def test_success_is_based_on_platform_status_not_submission(self):
        first = self.app.publish_live(self.sid, self.body())
        receipt = self.app.live_receipts(self.sid)[0]
        self.assertEqual(receipt["status"], "PROCESSING")
        self.assertEqual(receipt["request_id"], "platform-log-1")
        call = next(k for e, k in self.client.calls if e == "business/video/publish/")
        self.assertEqual(call["body"]["video_url"], self.app.origin + m.BASE + "/sample.mp4")
        self.assertNotIn("privacy_level", call["body"]["post_info"])
        self.client.post_ids = []
        self.app.refresh_live_post(self.sid, first["id"])
        self.assertEqual(self.app.live_receipts(self.sid)[0]["post_ids"], [])
        self.client.post_ids = ["7712345678901234567"]
        self.app.refresh_live_post(self.sid, first["id"])
        self.assertEqual(self.app.live_receipts(self.sid)[0]["status"], "PUBLISH_COMPLETE")
        self.assertEqual(self.app.live_receipts(self.sid)[0]["post_ids"], self.client.post_ids)
        second = self.app.publish_live(self.sid, self.body(operation_id="different-operation-1234"))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.publish_count(), 1)

    def test_timeout_and_missing_share_id_never_retry(self):
        for outcome in ("timeout", "missing_id"):
            with self.subTest(outcome=outcome):
                self.client.outcome = outcome
                with self.app.db() as db: db.execute("DELETE FROM live_posts")
                before = self.publish_count()
                first = self.app.publish_live(self.sid, self.body())
                self.assertEqual(self.app.live_receipts(self.sid)[0]["status"], "OUTCOME_UNKNOWN")
                self.assertEqual(self.app.publish_live(self.sid, self.body())["id"], first["id"])
                self.assertEqual(self.app.publish_live(self.sid, self.body(operation_id="different-operation-1234"))["id"], first["id"])
                self.assertEqual(self.publish_count(), before + 1)
                with self.assertRaises(m.ReviewError): self.app.publish_live(self.sid, self.body(caption="[TEST] Changed"))

    def test_confirmed_rejection_can_retry_with_a_new_operation(self):
        self.client.outcome = "reject"
        first = self.app.publish_live(self.sid, self.body())
        self.assertEqual(self.app.live_receipts(self.sid)[0]["status"], "REJECTED")
        self.client.outcome = "success"
        self.assertEqual(self.app.publish_live(self.sid, self.body())["id"], first["id"])
        self.assertEqual(self.publish_count(), 1)
        second = self.app.publish_live(self.sid, self.body(operation_id="new-operation-123456"))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.publish_count(), 2)

    def test_ledger_survives_session_expiry_and_reconnect(self):
        first = self.app.publish_live(self.sid, self.body())
        with self.app.db() as db: db.execute("UPDATE sessions SET expires=0")
        self.app.cleanup()
        with self.app.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM live_posts").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 1)
        token, _ = self.app.test_login("private-invitation")
        self.sid = self.app.session(token)["id"]
        with self.app.db() as db: db.execute("UPDATE session_roles SET role='integration_tester' WHERE session_id=?", (self.sid,))
        self.aid = self.connect(self.sid)
        self.assertEqual(self.app.live_receipts(self.sid)[0]["id"], first["id"])
        self.assertEqual(self.app.publish_live(self.sid, self.body())["id"], first["id"])
        self.assertEqual(self.publish_count(), 1)

    def test_restart_preserves_ambiguous_receipt(self):
        first = self.app.publish_live(self.sid, self.body())
        with self.app.db() as db: db.execute("UPDATE live_posts SET status='SUBMITTING',share_id='' WHERE id=?", (first["id"],))
        app = m.ReviewApp(self.env, self.client)
        self.assertEqual(app.live_receipts(self.sid)[0]["status"], "OUTCOME_UNKNOWN")
        with app.db() as db: db.execute("UPDATE session_roles SET role='integration_tester' WHERE session_id=?", (self.sid,))
        self.assertEqual(app.publish_live(self.sid, self.body())["id"], first["id"])
        self.assertEqual(self.publish_count(), 1)

    def test_simultaneous_clicks_make_one_outbound_publish(self):
        barrier = threading.Barrier(2)
        def publish(i):
            barrier.wait(timeout=5)
            return self.app.publish_live(self.sid, self.body(operation_id="parallel-operation-" + str(i)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(publish, [1, 2]))
        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual(self.publish_count(), 1)

    def test_unverified_material_never_reaches_tiktok_publish(self):
        Path(self.tmp.name, "url-property.json").write_text('{}')
        with self.assertRaises(m.ReviewError) as exc: self.app.publish_live(self.sid, self.body())
        self.assertEqual(exc.exception.code, "sample_url_unverified")
        self.assertEqual(self.publish_count(), 0)


class AuthorizationPageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = IntegrationTests()
        self.fixture.setUp()
        self.app = self.fixture.app
        self.client = self.fixture.client
        self.token, result = self.app.authorization_session()
        self.session = self.app.session(self.token)
        self.sid = self.session["id"]

    def tearDown(self):
        self.fixture.tearDown()

    def test_public_authorizer_and_legacy_invitation_cannot_publish(self):
        self.assertEqual(self.session["role"], "account_authorizer")
        aid = self.fixture.connect(self.sid)
        self.assertFalse(self.app.snapshot(self.session)["config"]["live_publishing"])
        with self.assertRaises(m.ReviewError) as exc:
            self.app.publish_live(self.sid, self.fixture.body(account_id=aid))
        self.assertEqual(exc.exception.status, 403)
        token, result = self.app.test_login("private-invitation")
        self.assertEqual(result["role"], "account_authorizer")
        self.assertEqual(self.fixture.publish_count(), 0)

    def test_logout_preserves_encrypted_grant_and_reauthorization_reuses_id(self):
        aid = self.fixture.connect(self.sid)
        snapshot = self.app.snapshot(self.session)
        first = snapshot["accounts"][0]["first_authorized"]
        self.assertTrue(first)
        self.assertNotIn("secret-test-token", json.dumps(snapshot))
        self.app.logout(self.sid)
        with self.app.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
            self.assertIsNotNone(row)
            self.assertNotIn("secret-test-token", row["token"])
        token, _ = self.app.authorization_session()
        fresh = self.app.session(token)
        self.assertEqual(self.app.snapshot(fresh)["accounts"], [])
        with self.assertRaises(m.ReviewError): self.app.account(fresh["id"], aid)
        recovered = self.fixture.connect(fresh["id"])
        self.assertEqual(recovered, aid)
        recovered_account = self.app.snapshot(fresh)["accounts"][0]
        self.assertEqual(recovered_account["first_authorized"], first)
        self.assertGreaterEqual(recovered_account["last_authorized"], first)
        with self.app.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts WHERE open_id='review-open-id'").fetchone()[0], 1)

    def test_expiry_retains_grant_and_revoke_failure_does_not_erase_it(self):
        aid = self.fixture.connect(self.sid)
        with self.app.db() as db: db.execute("UPDATE sessions SET expires=0 WHERE id=?", (self.sid,))
        self.app.cleanup()
        with self.app.db() as db:
            self.assertIsNotNone(db.execute("SELECT id FROM accounts WHERE id=?", (aid,)).fetchone())
        token, _ = self.app.authorization_session()
        sid = self.app.session(token)["id"]
        self.assertEqual(self.fixture.connect(sid), aid)
        from unittest.mock import patch
        with patch.object(self.client, "call", side_effect=m.ReviewError("tiktok_connection_error", "Network error", 502)):
            with self.assertRaises(m.ReviewError): self.app.disconnect(sid, aid)
        self.assertEqual(self.app.account(sid, aid)["id"], aid)
        self.app.disconnect(sid, aid)
        with self.app.db() as db:
            self.assertIsNone(db.execute("SELECT id FROM accounts WHERE id=?", (aid,)).fetchone())
            self.assertIsNone(db.execute("SELECT account_id FROM retained_accounts WHERE account_id=?", (aid,)).fetchone())

    def test_restart_downgrades_old_test_sessions_without_losing_grants(self):
        app = m.ReviewApp(self.fixture.env, self.client)
        old = app.session(self.fixture.token)
        self.assertEqual(old["role"], "account_authorizer")
        self.assertEqual(len(app.snapshot(old)["accounts"]), 1)
        with self.assertRaises(m.ReviewError): app.publish_live(old["id"], self.fixture.body())

    def test_failed_verification_is_visible_and_preserves_grant(self):
        aid = self.fixture.connect(self.sid)
        from unittest.mock import patch
        with patch.object(self.client, "call", side_effect=m.ReviewError("tiktok_connection_error", "Network error", 502)):
            with self.assertRaises(m.ReviewError): self.app.verify_account(self.sid, aid)
        row = self.app.snapshot(self.session)["accounts"][0]
        self.assertEqual(row["settings"]["last_check_error"], "tiktok_connection_error")
        self.assertTrue(self.app.account(self.sid, aid)["token"])
        self.app.verify_account(self.sid, aid)
        self.assertNotIn("last_check_error", self.app.snapshot(self.session)["accounts"][0]["settings"])

    def test_http_public_auth_session_is_csrf_scoped_and_returns_to_accounts(self):
        import urllib.request
        from urllib.error import HTTPError
        from http.cookiejar import CookieJar
        server = m.make_server(self.app, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = "http://127.0.0.1:" + str(server.server_port)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), m.NoRedirect())
        def request(path, body=None, csrf=None, origin=None):
            headers = {"Origin": origin or self.app.origin, "Content-Type": "application/json"}
            if csrf: headers["X-Review-CSRF"] = csrf
            req = urllib.request.Request(root + path, headers=headers, data=json.dumps(body).encode() if body is not None else None)
            try: response = opener.open(req)
            except HTTPError as exc: response = exc
            with response: return response.status, response.read(), response.headers
        try:
            status, html, _ = request(m.BASE + "/accounts")
            self.assertEqual(status, 200)
            self.assertNotIn(b'publish-form', html)
            self.assertEqual(request(m.BASE + "/api/accounts/session", {}, origin="https://evil.example")[0], 403)
            status, raw, _ = request(m.BASE + "/api/accounts/session", {})
            session = json.loads(raw)
            self.assertEqual(session["role"], "account_authorizer")
            self.assertEqual(request(m.BASE + "/api/authorize", {"mode": "live"})[0], 403)
            _, raw, _ = request(m.BASE + "/api/authorize", {"mode": "live"}, session["csrf"])
            state = parse_qs(urlsplit(json.loads(raw)["url"]).query)["state"][0]
            status, _, headers = request('/tt-oauth/callback?' + urlencode({"state":state,"error":"access_denied"}))
            self.assertEqual(status, 303)
            self.assertEqual(headers['Location'],m.BASE+'/accounts?oauth=declined')
            status, raw, _ = request(m.BASE + "/api/test/posts", {}, session["csrf"])
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(raw)["error"], "test_access_required")
            self.assertEqual(self.fixture.publish_count(), 0)
        finally:
            server.shutdown();server.server_close();thread.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
