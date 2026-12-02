import importlib.util
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet

spec = importlib.util.spec_from_file_location("review_server", Path(__file__).with_name("server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class FakeTikTok:
    def __init__(self):
        self.calls = []
    def call(self, endpoint, **kwargs):
        self.calls.append((endpoint, kwargs))
        if endpoint == "tt_user/oauth2/token/":
            return {"open_id": "review-open-id", "access_token": "secret-test-token", "refresh_token": "refresh-test-token", "scope": "user.info.basic,video.publish", "expires_in": 86400}
        if endpoint == "business/get/":
            return {"display_name": "Test reviewer", "profile_image": "https://example.invalid/avatar.png"}
        if endpoint == "business/video/settings/":
            return {"max_video_post_duration_sec": 600, "comment_disabled": False}
        return {}


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = FakeTikTok()
        self.env = {"REVIEW_ORIGIN": "http://127.0.0.1:8897", "REVIEW_DATA_DIR": self.tmp.name,
                    "REVIEW_USERNAME": "reviewer", "REVIEW_PASSWORD_HASH": m.password_hash("review-password"),
                    "REVIEW_ENCRYPTION_KEY": Fernet.generate_key().decode()}
        self.app = m.ReviewApp(self.env, self.client)
        self.token, result = self.app.login("reviewer", "review-password", "ip1")
        self.session = self.app.session(self.token)
        self.sid = self.session["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def connect_demo(self, scopes=None):
        state = self.app.authorize(self.sid, "demo")["state"]
        return self.app.demo_callback(self.sid, {"state": state, "approved": True, "scopes": scopes or m.SCOPES})["account_id"]

    def post(self, aid, **changes):
        return {"account_id": aid, "material_id": "review-sample-v1", "caption": "Review only", "consent": True,
                "rights_confirmed": True, "operation_id": "operation-1234567890", **changes}

    def test_authentication_and_expiry(self):
        with self.assertRaises(m.ReviewError):
            self.app.login("reviewer", "bad", "ip2")
        with self.assertRaises(m.ReviewError):
            self.app.session("made-up-session")
        with self.app.db() as db:
            db.execute("UPDATE sessions SET expires=0 WHERE id=?", (self.sid,))
        with self.assertRaises(m.ReviewError):
            self.app.session(self.token)
        self.app.cleanup()
        with self.app.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_state_is_bound_single_use_and_mode_specific(self):
        state = self.app.authorize(self.sid, "demo")["state"]
        other, _ = self.app.login("reviewer", "review-password", "ip2")
        other_sid = self.app.session(other)["id"]
        with self.assertRaises(m.ReviewError):
            self.app.consume_state(other_sid, state, "demo")
        with self.assertRaises(m.ReviewError):
            self.app.consume_state(self.sid, state, "live")
        self.app.demo_callback(self.sid, {"state": state, "approved": False})
        self.assertEqual(self.app.snapshot(self.session)["accounts"], [])
        with self.assertRaises(m.ReviewError):
            self.app.demo_callback(self.sid, {"state": state, "approved": True, "scopes": m.SCOPES})

    def test_session_accounts_cannot_be_read_or_mutated_by_another_session(self):
        aid = self.connect_demo()
        token, _ = self.app.login("reviewer", "review-password", "other")
        other = self.app.session(token)
        self.assertEqual(self.app.snapshot(other)["accounts"], [])
        for call in (lambda: self.app.account(other["id"], aid), lambda: self.app.disconnect(other["id"], aid),
                     lambda: self.app.publish_demo(other["id"], self.post(aid))):
            with self.assertRaises(m.ReviewError) as caught:
                call()
            self.assertEqual(caught.exception.status, 404)

    def test_demo_permission_consent_and_idempotency(self):
        aid = self.connect_demo(["user.info.basic"])
        with self.assertRaises(m.ReviewError) as caught:
            self.app.publish_demo(self.sid, self.post(aid))
        self.assertEqual(caught.exception.code, "permission_not_granted")
        aid = self.connect_demo()
        for overrides in ({"consent": False}, {"rights_confirmed": False}, {"material_id": "production-6695045"}):
            with self.assertRaises(m.ReviewError):
                self.app.publish_demo(self.sid, self.post(aid, **overrides))
        first = self.app.publish_demo(self.sid, self.post(aid))
        second = self.app.publish_demo(self.sid, self.post(aid))
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        with self.assertRaises(m.ReviewError):
            self.app.publish_demo(self.sid, self.post(aid, caption="Different post"))
        self.assertEqual(self.client.calls, [])
        self.assertEqual(len(self.app.snapshot(self.session)["posts"]), 1)

    def test_missing_credentials_never_redirect_to_fake_tiktok(self):
        with self.assertRaises(m.ReviewError) as caught:
            self.app.authorize(self.sid, "live")
        self.assertEqual(caught.exception.code, "app_approval_pending")
        self.assertEqual(self.client.calls, [])

    def test_live_exchange_encrypts_grant_and_cannot_publish(self):
        self.app.auth_url = "https://www.tiktok.com/v2/auth/authorize?client_key=test&redirect_uri=" + self.app.redirect_uri
        self.app.client_id, self.app.client_secret = "test-id", "test-secret"
        result = self.app.authorize(self.sid, "live")
        state = m.parse_qs(m.urlsplit(result["url"]).query)["state"][0]
        self.assertEqual(self.app.live_callback(self.sid, {"state": [state], "auth_code": ["one-time-test-code"]}), "connected")
        snapshot = self.app.snapshot(self.session)
        encoded = json.dumps(snapshot)
        self.assertNotIn("secret-test-token", encoded)
        self.assertNotIn("refresh-test-token", encoded)
        self.assertNotIn("review-open-id", encoded)
        self.assertNotIn(b"secret-test-token", self.app.db_path.read_bytes())
        first = self.client.calls[0]
        self.assertEqual(first[0], "tt_user/oauth2/token/")
        self.assertEqual(first[1]["body"]["redirect_uri"], self.app.redirect_uri)
        with self.assertRaises(m.ReviewError) as caught:
            self.app.publish_demo(self.sid, self.post(snapshot["accounts"][0]["id"]))
        self.assertEqual(caught.exception.code, "live_publishing_disabled")
        self.app.disconnect(self.sid, snapshot["accounts"][0]["id"])
        self.assertEqual(self.client.calls[-1][0], "tt_user/oauth2/revoke/")

    def test_oauth_config_rejects_non_tiktok_and_wrong_callback(self):
        for url in ("https://evil.example/authorize", "https://www.tiktok.com/v2/auth/authorize?redirect_uri=https://evil.example/"):
            with self.assertRaises(ValueError):
                m.ReviewApp({**self.env, "TT_REVIEW_CLIENT_ID": "id", "TT_REVIEW_CLIENT_SECRET": "secret", "TT_REVIEW_AUTHORIZATION_URL": url})

    def test_http_csrf_origin_route_boundary_and_public_pages(self):
        server = m.make_server(self.app, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = "http://127.0.0.1:" + str(server.server_port)
        def request(path, body=None, cookie=None, origin=None, csrf=None):
            headers = {}
            if body is not None: headers["Content-Type"] = "application/json"
            if cookie: headers["Cookie"] = cookie
            if origin: headers["Origin"] = origin
            if csrf: headers["X-Review-CSRF"] = csrf
            try:
                response = urlopen(Request(root + path, headers=headers, data=json.dumps(body).encode() if body is not None else None))
            except HTTPError as exc:
                response = exc
            with response:
                return response.status, response.read(), response.headers
        try:
            for path in (m.BASE + "/", m.BASE + "/guide", m.BASE + "/privacy"):
                self.assertEqual(request(path)[0], 200)
            self.assertEqual(request(m.BASE + "/api/workspace")[0], 401)
            cookie = self.app.cookie_name + "=" + self.token
            self.assertEqual(request(m.BASE + "/api/authorize", {"mode": "demo"}, cookie, "https://evil.example", self.session["csrf"])[0], 403)
            self.assertEqual(request(m.BASE + "/api/authorize", {"mode": "demo"}, cookie, self.app.origin, "wrong")[0], 403)
            for path in (m.BASE + "/api/admin/tt-posts", m.BASE + "/../.env", m.BASE + "/api/../../api/admin/users", "/api/admin/users"):
                self.assertEqual(request(path, cookie=cookie)[0], 404)
            self.assertEqual(request(m.BASE + "/api/workspace", cookie="feishu_session=pretend-production-session")[0], 401)
            self.assertEqual(request(m.BASE + "/api/workspace", cookie=cookie)[0], 200)
            result = request(m.BASE + "/api/logout", {}, cookie, self.app.origin, self.session["csrf"])
            self.assertEqual(result[0], 200)
            self.assertIn("Max-Age=0", result[2]["Set-Cookie"])
            self.assertEqual(request(m.BASE + "/api/workspace", cookie=cookie)[0], 401)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
