"""No network, COS or real user credentials are needed for these tests."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests

from features.moboreels_library.catalog import LANGUAGES
from features.moboreels_library.db import DatabaseError
from features.moboreels_library.material_intake import ENDPOINT, MARKETS, IntakeError, MaterialIntake
from features.moboreels_library.settings import Settings


class MissingObject(Exception):
    def get_status_code(self):
        return 404


class IntakeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sample.mp4"
        self.path.write_bytes(b"fixture")
        self.size = self.path.stat().st_size
        self.sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.settings = SimpleNamespace(job_db_path=str(self.path.with_name("users.db")))
        self.db, self.cos, self.http = Mock(), Mock(), Mock()
        env = dict(ADMIN_MAPPING_MYSQL_DATABASE="fixture", COS_BUCKET="bucket-1000",
                   COS_REGION="ap-hongkong", AD_MATERIAL_SOURCE_API_TOKEN="test-only")
        self.io = MaterialIntake(self.settings, env=env, db=self.db, cos=self.cos, http=self.http)
        self.drama = dict(story_id="210046322", lang_id=3, story_name="A title")
        self.req = self.io.request(self.drama, 39, self.sha, "a/name.mp4-1")
        self.row = dict(self.req, id=89, data_source=6, is_delete=0, product="社媒moboreel",
                        type=2, data_source_id=self.drama["story_id"])
        self.link = dict(id=71, source_id=89, source_type=3)
        self.head = {"Content-Length": str(self.size), "x-cos-meta-sha256": self.sha}
        self.cos.get_object_acl.return_value = {
            "AccessControlList": {"Grant": {"Permission": "READ", "Grantee": {
                "Type": "Group", "URI": "http://cam.qcloud.com/groups/global/AllUsers"}}}}
        self.http.head.return_value = SimpleNamespace(status_code=200, headers=self.head)

    def test_tenant_email_and_unique_active_user(self):
        with closing(sqlite3.connect(self.settings.job_db_path)) as conn:
            conn.execute("CREATE TABLE drama_admin_user(tenant_key, user_id, status, email)")
            conn.executemany("INSERT INTO drama_admin_user VALUES(?,?,?,?)", [
                ("tenant", "user", "active", " Real@example.net "),
                ("other", "user", "active", "other@example.net"),
                ("tenant", "disabled", "disabled", "disabled@example.net")])
            conn.commit()
        actor = {"tenant_key": "tenant", "user_id": "user", "email": "spoof@example.net"}
        self.db._read.return_value = [{"id": "39"}]
        self.assertEqual(self.io.initiator(actor), 39)
        sql = self.db._read.call_args.args[0]
        self.assertIn("real@example.net".encode().hex(), sql)
        self.assertNotIn("spoof@example.net".encode().hex(), sql)
        self.assertIn("status=0", sql)
        self.assertIn("`fixture`.admin_user_group", sql)
        for bad in (dict(actor, user_id="disabled"), dict(actor, tenant_key="unknown"), {}):
            with self.assertRaises(IntakeError):
                self.io.initiator(bad)
        self.db._read.return_value = [{"id": 39}, {"id": 51}]
        with self.assertRaises(IntakeError):
            self.io.initiator(actor)

    def test_signature_excludes_operator_and_name_but_not_version_or_bytes(self):
        r = self.req
        self.assertEqual((r["app_id"], r["content_id"], r["language"], r["country"]),
                         (3642, "210046322", "en", "US"))
        self.assertEqual((r["user_id"], r["initiator"], r["category"]), (248, 39, "dramawave_post"))
        self.assertNotIn("/", r["name"])
        self.assertTrue(r["name"].endswith(".mp4"))
        other = self.io.request(self.drama, 777, self.sha, "renamed.mp4")
        self.assertEqual((r["content_sign"], r["url"]), (other["content_sign"], other["url"]))
        for drama, sha in ((dict(self.drama, story_id="other"), self.sha),
                           (dict(self.drama, lang_id=4), self.sha), (self.drama, "a" * 64)):
            self.assertNotEqual(r["content_sign"], self.io.request(drama, 39, sha, "file")["content_sign"])
        self.assertEqual(set(MARKETS), set(LANGUAGES))
        with self.assertRaises(IntakeError):
            self.io.request(dict(self.drama, lang_id=999), 39, self.sha, "file")

    def test_long_names_keep_chinese_and_source_id_in_filesystem_budget(self):
        name = "英语素材_测试_" + "超长中文原文件名" * 70 + "_#12345678#.mp4-1"
        req = self.io.request(self.drama, 39, self.sha, name)
        self.assertLessEqual(len(req["name"].encode("utf-8")), 255)
        self.assertTrue(req["name"].startswith("英语素材_测试_"))
        self.assertTrue(req["name"].endswith("#12345678#_" + req["content_sign"][:12] + ".mp4"))
        self.assertNotIn("\ufffd", req["name"])
        self.assertEqual(len(req["content_sign"]), 64)
        self.assertLess(len(req["url"]), 255)
        with self.assertRaises(IntakeError):
            self.io.request(dict(self.drama, story_id="1" * 51), 39, self.sha, name)

    def test_cos_upload_and_reuse_with_no_overwrite(self):
        self.cos.head_object.side_effect = [MissingObject(), self.head, self.head]
        self.io.ensure_file(self.path, self.req, self.sha, self.size)
        self.path.unlink()
        self.io.ensure_file(self.path, self.req, self.sha, self.size)
        self.cos.upload_file.assert_called_once()
        kwargs = self.cos.upload_file.call_args.kwargs
        self.assertEqual(kwargs["Metadata"]["x-cos-meta-sha256"], self.sha)
        self.assertTrue(self.req["url"].endswith("/" + kwargs["Key"]))
        self.assertEqual(kwargs["ACL"], "public-read")
        self.assertEqual(self.http.head.call_count, 2)
        self.assertFalse(self.http.head.call_args.kwargs["allow_redirects"])
        self.http.post.assert_not_called()

    def test_private_or_mismatched_copy_not_promoted_to_material(self):
        self.cos.head_object.return_value = self.head
        self.cos.get_object_acl.return_value = {"AccessControlList": {"Grant": []}}
        with self.assertRaisesRegex(IntakeError, "读取权限"):
            self.io.ensure_file(self.path, self.req, self.sha, self.size)
        self.cos.upload_file.assert_not_called()
        self.cos.put_object_acl.assert_not_called()
        self.http.post.assert_not_called()

    def test_changed_corrupt_and_redirected_objects_do_not_get_submitted(self):
        self.path.write_bytes(b"tamper!")
        self.cos.head_object.side_effect = [MissingObject(), dict(self.head, **{"Content-Length": "1"}), self.head]
        self.http.head.return_value.status_code = 302
        for req in (self.req, self.req, self.req, dict(self.req, url="https://untrusted.invalid/object")):
            with self.assertRaises(IntakeError):
                self.io.ensure_file(self.path, req, self.sha, self.size)
        self.cos.upload_file.assert_not_called()
        self.http.head.assert_called_once()
        self.http.post.assert_not_called()

    def test_submit_is_single_attempt_and_treats_uncertainty_as_readback_only(self):
        for http, body, kind in [
            (200, {"code": 0, "data": {"id": 71}}, "accepted"),
            (200, {"code": -1, "message": "素材已经存在!"}, "duplicate"),
            (200, {"code": -1, "message": "参数错误"}, "failed"),
            (403, {}, "failed"), (302, {}, "unknown"), (200, {}, "unknown"),
            (200, {"code": -2, "data": {"id": 71}}, "unknown"),
            (503, {"code": -1, "message": "error"}, "unknown"),
            (200, {"code": 0, "data": {"id": True}}, "unknown"),
        ]:
            with self.subTest(body=body, http=http):
                self.http.reset_mock()
                self.http.post.return_value = Mock(status_code=http, json=Mock(return_value=body))
                state, rid, _ = self.io.submit(self.req)
                self.assertEqual((state, rid), (kind, "71" if kind == "accepted" else ""))
                self.http.post.assert_called_once()
                self.assertEqual(self.http.post.call_args.args[0], ENDPOINT)
                self.assertFalse(self.http.post.call_args.kwargs["allow_redirects"])
        self.http.reset_mock()
        self.http.post.side_effect = requests.ConnectionError("sensitive output")
        state, _, error = self.io.submit(self.req)
        self.assertEqual(state, "unknown")
        self.assertNotIn("sensitive", error)
        self.http.post.assert_called_once()

    def test_mobo_empty_country_still_requires_language_and_exact_receipt(self):
        row = dict(self.row, country="")
        self.db._read.side_effect = [[row], [self.link], [dict(row, country="XX")],
                                     [dict(row, language="")], [row], [dict(self.link, source_id=404)]]
        self.assertEqual(self.io.formal(self.req, "71"), ("89", "71", ""))
        for _ in range(3):
            self.assertTrue(self.io.formal(self.req, "71")[2])
        self.http.post.assert_not_called()

    def test_formal_readback_distinguishes_receipt_from_material_and_other_operator(self):
        self.db._read.side_effect = [[self.row], [self.link]]
        self.assertEqual(self.io.formal(self.req, receipt_id="71"), ("89", "71", ""))
        self.assertIn("WHERE id=71", self.db._read.call_args.args[0])
        another = dict(self.row, initiator="55", name="old.mp4")
        self.db._read.side_effect = [[another], [another], [self.link]]
        self.assertTrue(self.io.formal(self.req)[2])
        self.assertEqual(self.io.formal(self.req, existing=True), ("89", "71", ""))
        self.assertIn("source_id=89 AND source_type=3", self.db._read.call_args.args[0])
        self.http.post.assert_not_called()

    @patch("features.moboreels_library.db.subprocess.run")
    def test_existing_replica_parser_and_schema(self, command):
        cfg = Settings(self.path.parent, "institution", "", "", "reader", "")
        io = MaterialIntake(cfg, env={"ADMIN_MAPPING_MYSQL_DATABASE": "kunlunads_dev"})
        command.side_effect = [
            SimpleNamespace(returncode=0, stdout="1\n" + json.dumps(row) + "\n")
            for row in [self.row, self.link]
        ]
        self.assertEqual(io.formal(self.req), ("89", "71", ""))
        for c, table in zip(command.call_args_list, ("ads_custom_source", "ads_source")):
            self.assertIn("--port=63350", c.args[0])
            self.assertIn("SELECT @@read_only", c.kwargs["input"])
            self.assertIn("`kunlunads_dev`." + table, c.kwargs["input"])
            self.assertIn("SELECT JSON_OBJECT(", c.kwargs["input"])
        with self.assertRaises(IntakeError):
            MaterialIntake(cfg, env={"ADMIN_MAPPING_MYSQL_DATABASE": "injected`schema"})

    def test_never_reconcile_ambiguous_missing_or_wrong_receipts(self):
        for rows in ([], [self.row, self.row], [dict(self.row, product="MoboDrama")],
                     [dict(self.row, language="fr")], [dict(self.row, is_delete=1)],
                     [dict(self.row, data_source_id="different")], [dict(self.row, url="changed")]):
            self.db._read.side_effect = [rows]
            mid, rid, issue = self.io.formal(self.req, existing=True)
            self.assertEqual((mid, rid), ("", ""))
            self.assertEqual(bool(issue), bool(rows))
        for links in ([], [self.link, self.link], [dict(self.link, source_type=4)],
                      [dict(self.link, source_id="88")], [dict(self.link, id=72)]):
            self.db._read.side_effect = [[self.row], links]
            self.assertTrue(self.io.formal(self.req, receipt_id="71")[2])
        self.db._read.side_effect = DatabaseError("sensitive db error")
        with self.assertRaisesRegex(IntakeError, "素材目录查询失败"):
            self.io.formal(self.req)
        self.http.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
