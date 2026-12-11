import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from . import test_accounts, manual_web
from .errors import AccountsError
from .manual import FLAGS
from .test_accounts import ACTOR, OTHER


class OperatorPublishingTests(unittest.TestCase):
    start = test_accounts.AccountsTests.start
    grant = test_accounts.AccountsTests.grant
    tearDown = test_accounts.AccountsTests.tearDown

    def setUp(self):
        test_accounts.AccountsTests.setUp(self)
        self.aid = self.grant()
        self.client.open_id = "second"
        self.bid = self.grant()
        for aid, channel in [(self.aid, "100"), (self.bid, "200")]:
            self.app.channels.bind(
                "company",
                dict(
                    channel_id=channel, account_id=aid, verified_username="example", legacy_identity=channel
                ),
            )
        self.manual = self.app.manual
        self.guard = patch.object(self.manual, "check_restrictions").start()
        patch.object(self.manual, "check_media").start()
        self.addCleanup(patch.stopall)
        self.material = self.manual.add_media(ACTOR, dict(name="test material", sha="a" * 64, seconds=15))
        self.policy = dict.fromkeys(FLAGS, False)
        self.policy.update(caption="My caption", privacy_level="PUBLIC_TO_EVERYONE")
        self.data = dict(
            media=self.material["id"],
            accounts=[self.aid, self.bid],
            policy=self.policy,
            consent=True,
            request_key="confirm-test-00001",
        )
        self.writes = []
        self.limits = {"second": 600, "account-open-id": 600}
        self.timeout = False
        original = self.client.call

        def call(endpoint, body=None, token=None, params=None):
            if endpoint == "business/video/settings/":
                return {
                    "max_video_post_duration_sec": self.limits[params["business_id"]],
                    "comment_disabled": True,
                }
            if endpoint == "business/video/publish/":
                self.writes.append(dict(body))
                if self.timeout:
                    raise AccountsError("tiktok_connection_error", "timeout", 502)
                return {"share_id": "test-receipt"}
            if endpoint == "business/publish/status/":
                return {"status": "PUBLISH_COMPLETE", "post_ids": ["999"]}
            return original(endpoint, body, token, params)

        self.client.call = call

    def test_mixed_batch_checks_real_duration_and_preserves_success(self):
        self.limits["second"] = 10
        self.assertFalse(
            self.manual.preview(ACTOR, dict(account=self.bid, media=self.material["id"]))["allowed"]
        )
        self.assertTrue(
            self.manual.preview(ACTOR, dict(account=self.aid, media=self.material["id"]))["allowed"]
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(lambda _: self.manual.submit(ACTOR, self.data)["id"], range(2)))
        self.assertEqual(result[0], result[1])
        batch = result[0]
        self.assertEqual(self.writes, [])
        for aid in (self.aid, self.bid):
            self.manual.process(batch, aid)
        self.manual.process(batch, self.aid)
        self.assertEqual(len(self.writes), 1)
        rows = {r["account"]: r for r in self.manual.detail(ACTOR, batch)["items"]}
        self.assertEqual(rows[self.aid]["state"], "published")
        self.assertEqual(rows[self.aid]["post_ids"], ["999"])
        self.assertEqual(rows[self.bid]["state"], "failed")

    def test_timeout_cannot_resend_or_create_overlapping_batch(self):
        self.timeout = True
        self.data["accounts"] = [self.aid]
        batch = self.manual.submit(ACTOR, self.data)["id"]
        self.manual.process(batch, self.aid)
        self.assertEqual(self.manual.submit(ACTOR, self.data)["id"], batch)
        self.manual.process(batch, self.aid)
        with self.assertRaises(AccountsError):
            self.manual.submit(ACTOR, dict(self.data, request_key="different-confirm-111"))
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.manual.detail(ACTOR, batch)["items"][0]["state"], "unknown")

    def test_owner_scope_checked_again_after_confirm(self):
        b = self.manual.submit(ACTOR, self.data)["id"]
        self.assertEqual(self.manual.home(OTHER)["history"], [])
        for fn in (
            lambda: self.manual.detail(OTHER, b),
            lambda: self.manual.media(OTHER, self.material["id"]),
            lambda: self.manual.preview(OTHER, dict(account=self.aid, media=self.material["id"])),
        ):
            with self.assertRaises(AccountsError):
                fn()
        with self.app.db() as db:
            db.execute("UPDATE accounts SET user_id=? WHERE id=?", (OTHER["user_id"], self.aid))
        self.manual.process(b, self.aid)
        self.assertEqual(self.writes, [])
        items = {item["account"]: item for item in self.manual.detail(ACTOR, b)["items"]}
        self.assertEqual(items[self.aid]["state"], "failed")

    def test_no_consent_missing_limit_and_long_video_do_not_publish(self):
        with self.assertRaises(AccountsError):
            self.manual.submit(ACTOR, dict(self.data, consent=False))
        long_video = self.manual.add_media(ACTOR, dict(name="25m33s", sha="b" * 64, seconds=1533))
        preview = self.manual.preview(ACTOR, dict(media=long_video["id"], account=self.aid))
        self.assertEqual((preview["allowed"], preview["limit"]), (False, 600))
        self.limits["second"] = None
        with self.assertRaises(AccountsError):
            self.manual.preview(ACTOR, dict(media=self.material["id"], account=self.bid))
        self.assertEqual(self.writes, [])

    def test_request_cannot_forge_material_or_actor(self):
        h = SimpleNamespace(
            command="POST",
            _require_same_origin_json=lambda: True,
            _read_json=lambda: dict(self.data, actor=OTHER, video_url="https://example.invalid", seconds=1),
        )
        ctx = {"json_response": Mock(), "append_audit_log": Mock()}
        with patch.object(manual_web.routes, "call", return_value={"id": "test"}) as call:
            manual_web.dispatch(h, urlsplit("/api/tt-accounts/manual/submit"), ctx, ACTOR, ACTOR)
            self.assertEqual(call.call_args.args[1], {"actor": ACTOR, "data": self.data})
            h._require_same_origin_json = lambda: False
            manual_web.dispatch(h, urlsplit("/api/tt-accounts/manual/submit"), ctx, ACTOR, ACTOR)
            self.assertEqual(call.call_count, 1)
        self.assertEqual(self.writes, [])

    def test_channel_disabled_between_preview_and_submission(self):
        self.data["accounts"] = [self.aid]
        self.manual.preview(ACTOR, dict(media=self.material["id"], account=self.aid))
        batch = self.manual.submit(ACTOR, self.data)["id"]
        self.guard.side_effect = AccountsError("channel_restricted", "restricted", 409)
        self.manual.process(batch, self.aid)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.manual.detail(ACTOR, batch)["items"][0]["state"], "failed")

    def test_import_probes_actual_bytes_and_never_contacts_tiktok(self):
        import io
        import shutil
        import subprocess
        import hashlib

        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg and ffprobe required")
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=64x64:r=8",
                    "-t",
                    "1",
                    "-c:v",
                    "mpeg4",
                    str(clip),
                ],
                check=True,
            )
            raw = clip.read_bytes()
            handler = SimpleNamespace(
                headers={
                    "Origin": "https://ai.yingliangads.com",
                    "Host": "ai.yingliangads.com",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(raw)),
                    "X-TT-Manual-Upload": "1",
                    "X-TT-File-Name": "test.mp4",
                },
                rfile=io.BytesIO(raw),
            )
            storage = Mock()
            with patch.object(manual_web, "UPLOAD_TMP", Path(tmp)):
                item = manual_web.ingest(
                    handler, {"get_cos_client": lambda: storage, "COS_BUCKET": "ads-ai-1306474899"}
                )
                self.assertAlmostEqual(item["seconds"], 1, places=1)
                self.assertEqual(item["sha"], hashlib.sha256(raw).hexdigest())
                self.assertEqual(storage.upload_file.call_count, 1)
                handler.headers["Origin"] = "https://other.invalid"
                with self.assertRaises(manual_web.routes.ClientError):
                    manual_web.ingest(handler, {})
        self.assertEqual(self.writes, [])

    def test_catalog_owner_tenant_and_immutable_output(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            db = sqlite3.connect(path)
            db.executescript("""CREATE TABLE tt_auto_template_version(template_id,version,config_json);
            CREATE TABLE tt_auto_task(id,template_id,template_version,material_id,prepared_output_sha256,
            prepared_duration_sec,prepared_media_url,selection_json);""")
            sha = "e" * 64
            for i, actor in enumerate((ACTOR, OTHER, dict(ACTOR, tenant_key="foreign"), ACTOR), 1):
                db.execute(
                    "INSERT INTO tt_auto_template_version VALUES(?,?,?)",
                    (i, 1, json.dumps({"creator": actor})),
                )
                url = manual_web.CDN + "ee/" + sha + ".mp4" if i < 4 else "https://example.invalid/a"
                db.execute(
                    "INSERT INTO tt_auto_task VALUES(?,?,?,?,?,?,?,?)", (i, i, 1, str(i), sha, 5, url, "{}")
                )
            db.commit()
            db.close()
            with patch.object(manual_web, "PROMOTION", str(path)):
                self.assertEqual([r["task"] for r in manual_web.personal_catalog(ACTOR)], [1])
                self.assertEqual(manual_web.personal_catalog(ACTOR, task=2), [])
