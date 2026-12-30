import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from studio import make_app
from tiktok import Problem, post_settings, validate_upload_url
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.test import Client
from werkzeug.wrappers import Response

ORIGIN = "https://ai.yingliangads.com"
BASE = "/creators-sandbox/"
HEADERS = {"Origin": ORIGIN, "X-Studio-Request": "1"}
INFO = {
    "creator_username": "sandbox_example",
    "creator_nickname": "Example",
    "max_video_post_duration_sec": 600,
    "privacy_level_options": ["SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS"],
    "duet_disabled": True,
    "comment_disabled": False,
    "stitch_disabled": False,
}
BODY = {
    "privacy": "SELF_ONLY",
    "duration": 30,
    "size": 4,
    "consent": True,
    "mime": "video/mp4",
    "caption": "Test",
    "username": "sandbox_example",
    "intent": "01234567-89ab-cdef-0123-456789abcdef",
    "comment": False,
    "duet": False,
    "stitch": False,
    "commercial": False,
    "own": False,
    "branded": False,
    "aigc": False,
}


class StudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = make_app(
            {
                "STUDIO_DATABASE": str(Path(self.tmp.name) / "test.db"),
                "STUDIO_ENCRYPTION_KEY": Fernet.generate_key().decode(),
                "STUDIO_SESSION_KEY": "fixture",
                "STUDIO_CLIENT_KEY": "unit",
                "STUDIO_CLIENT_SECRET": "unit",
                "STUDIO_BASE": BASE,
            }
        )
        self.mount = DispatcherMiddleware(
            Response("not found", 404), {BASE.rstrip("/"): self.app}
        )
        self.client = Client(self.mount, Response)

    def request(self, path, body=None, client=None):
        call = (client or self.client).open
        return call(
            BASE + path,
            method="GET" if body is None else "POST",
            json=body,
            base_url=ORIGIN,
            headers=HEADERS,
        )

    def register(self, name, client=None):
        result = self.request(
            "api/auth/register",
            {"name": name, "password": "test-credential-22", "terms": True},
            client,
        )
        self.assertEqual(result.status_code, 200)
        return result

    def authorize(self, client=None, open_id="test-id"):
        start = self.request("api/connect", {}, client).json["url"]
        state = parse_qs(urlsplit(start).query)["state"][0]
        with patch(
            "tiktok.TikTok.grant",
            return_value={
                "access_token": "fixture-access",
                "refresh_token": "fixture-refresh",
                "open_id": open_id,
                "scope": "video.publish",
                "expires_in": 3600,
            },
        ):
            r = self.request("callback?state=" + state + "&code=test", client=client)
        self.assertEqual(r.status_code, 302)
        return state, r.location

    def test_shared_icon_on_public_pages(self):
        icon = BASE + "static/app-icon.png"
        for path in ("", "privacy", "terms"):
            with self.subTest(path=path):
                response = self.request(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                head = html.split("</head>", 1)[0]
                header = html.split("<header>", 1)[1].split("</header>", 1)[0]
                self.assertIn('rel="icon"', head)
                self.assertIn(f'href="{icon}"', head)
                self.assertIn(f'src="{icon}"', header)
        with self.request("static/app-icon.png") as asset:
            self.assertEqual(asset.status_code, 200)
            self.assertEqual(asset.mimetype, "image/png")

    def test_public_auth_and_owner_scoped_captions(self):
        with self.request("static/studio.js") as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.request("api/posts").status_code, 401)
        self.assertEqual(
            self.client.post(
                BASE + "api/auth/register", json={}, base_url=ORIGIN
            ).status_code,
            403,
        )
        self.register("member.a")
        self.assertEqual(self.request("api/me").json["name"], "member.a")
        self.assertEqual(
            self.request("api/captions", {"text": "first"}).json[0]["text"], "first"
        )
        other = Client(self.mount, Response)
        self.register("member.b", other)
        self.assertEqual(self.request("api/captions", client=other).json, [])
        self.request("api/auth/logout", {})
        self.assertEqual(self.request("api/me").json["name"], "")

    def test_single_use_state_and_account_isolation(self):
        self.register("creator.a")
        state, _ = self.authorize()
        aid = self.request("api/accounts").json[0]["id"]
        with patch("tiktok.TikTok.grant") as token:
            self.request("callback?state=" + state + "&code=duplicate")
            token.assert_not_called()
        other = Client(self.mount, Response)
        self.register("creator.b", other)
        self.authorize(other)
        self.assertEqual(self.request("api/accounts", client=other).json, [])
        self.assertEqual(
            self.request("api/accounts/" + aid + "/info", client=other).status_code, 404
        )
        self.assertEqual(
            self.request("api/accounts/" + aid + "/unlink", {}, other).status_code, 404
        )

    def test_creator_rules(self):
        for change in (
            {"privacy": ""},
            {"privacy": "PUBLIC_TO_EVERYONE"},
            {"duration": 1533},
            {"duet": True},
            {"consent": False},
            {"commercial": True},
            {"commercial": True, "branded": True},
            {"caption": "🍋" * 1101},
            {"mime": "text/plain"},
        ):
            with self.subTest(change=list(change)), self.assertRaises(Problem):
                post_settings(INFO, dict(BODY, **change), False)
        with self.assertRaises(Problem):
            post_settings(INFO, dict(BODY, privacy="MUTUAL_FOLLOW_FRIENDS"), True)
        payload = post_settings(INFO, dict(BODY, size=13 * 1024 * 1024), True)
        self.assertEqual(payload["source_info"]["total_chunk_count"], 2)
        self.assertTrue(payload["post_info"]["disable_duet"])
        for url in (
            "https://unrelated.example/video/?token=x",
            "https://open.tiktokapis.com/video/?token=x",
            "https://open-upload.tiktokapis.com.example.org/upload/?token=x",
        ):
            with self.assertRaises(Problem):
                validate_upload_url(url)
        for url in (
            "https://open-upload.tiktokapis.com/upload/?upload_token=example",
            "https://upload.us.tiktokapis.com/video/?upload_id=example",
            "https://open-upload.tiktokapis.us/video/?upload_token=example",
        ):
            self.assertEqual(validate_upload_url(url), url)

    def test_blocked_upload_keeps_receipt_but_never_transfers(self):
        self.register("receipt.test")
        self.authorize()
        aid = self.request("api/accounts").json[0]["id"]
        with (
            patch("tiktok.TikTok.creator", return_value=dict(INFO)),
            patch("tiktok.TikTok.call") as invoke,
        ):
            invoke.return_value = {
                "publish_id": "fixture-blocked",
                "upload_url": "https://unrelated.example/upload/?fixture",
            }
            self.assertEqual(
                self.request("api/accounts/" + aid + "/posts", BODY).status_code, 502
            )
            job = self.request("api/posts").json[0]
            self.assertEqual(job["status"], "UPLOAD_BLOCKED")
            invoke.return_value = {"status": "FAILED", "fail_reason": "upload_expired"}
            self.assertEqual(
                self.request("api/posts/" + job["id"] + "/status").json["status"],
                "FAILED",
            )
            self.assertEqual(
                invoke.call_args.kwargs["body"], {"publish_id": "fixture-blocked"}
            )

    def test_revalidate_before_init_and_no_duplicate_on_replay(self):
        self.register("alice.kol")
        self.authorize()
        aid = self.request("api/accounts").json[0]["id"]
        path = "api/accounts/" + aid + "/posts"
        with (
            patch("tiktok.TikTok.creator", return_value=dict(INFO)),
            patch("tiktok.TikTok.call") as invoke,
        ):
            self.assertEqual(self.request("api/accounts/" + aid + "/info").json, INFO)
            self.assertEqual(
                self.request(
                    path, dict(BODY, privacy="PUBLIC_TO_EVERYONE")
                ).status_code,
                400,
            )
            invoke.assert_not_called()
            invoke.return_value = {
                "publish_id": "fixture-publish",
                "upload_url": "https://open-upload.tiktokapis.com/video/?fixture",
            }
            job = self.request(path, BODY).json["id"]
            self.assertEqual(self.request(path, BODY).json, {"id": job, "reused": True})
            invoke.assert_called_once()
            with patch(
                "studio.requests.put", return_value=Mock(status_code=201)
            ) as put:
                opts = {
                    "method": "PUT",
                    "base_url": ORIGIN,
                    "data": b"unit",
                    "headers": dict(HEADERS, **{"Content-Range": "bytes 0-3/4"}),
                }
                self.assertEqual(
                    self.client.open(BASE + "api/posts/" + job + "/chunk", **opts).json[
                        "offset"
                    ],
                    4,
                )
                self.assertEqual(
                    self.client.open(
                        BASE + "api/posts/" + job + "/chunk", **opts
                    ).status_code,
                    409,
                )
                put.assert_called_once()
            invoke.return_value = {"status": "PUBLISH_COMPLETE"}
            self.assertEqual(
                self.request("api/posts/" + job + "/status").json["status"],
                "PUBLISH_COMPLETE",
            )
        self.assertEqual(
            self.request("api/posts").json[0]["status"], "PUBLISH_COMPLETE"
        )


if __name__ == "__main__":
    unittest.main()
