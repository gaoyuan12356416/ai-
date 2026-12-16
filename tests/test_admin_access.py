"""Exercise the real normalization rules and audit schema without booting production workers."""
import ast
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from features import admin_access

ROOT = Path(__file__).resolve().parents[1]
RETIRED = {"ad_control_center", "ad_control_v3", "ad_material_tasks", "ad_material_test"}
ACTOR = {"role": "admin", "user_id": "admin", "name": "示例管理员"}


def contract():
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    constants = {"MODULE_PERMISSIONS", "DEFAULT_USER_PERMISSIONS", "ADMIN_PERMISSIONS", "AUDIT_LOG_TABLE_SQL"}
    nodes = [n for n in tree.body if (
        isinstance(n, ast.Assign) and any(getattr(t, "id", "") in constants for t in n.targets)
    ) or (isinstance(n, ast.FunctionDef) and n.name in ("normalize_user_permissions", "parse_json_text"))]
    env = {"json": json}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "app.py", "exec"), env)
    return env


def initialize(db, env):
    db.execute("""CREATE TABLE drama_admin_user(user_id TEXT PRIMARY KEY,role TEXT,
                  last_source TEXT,permissions_json TEXT,updated_at TEXT)""")
    db.execute(env["AUDIT_LOG_TABLE_SQL"])


def change(uid="u1", grant=("tt_promotion_channels",), revoke=(), expected=()):
    return dict(user_id=uid, role="user", grant=list(grant), revoke=list(revoke), expected=list(expected))


class AdminAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = contract()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.connect = lambda: sqlite3.connect(str(Path(directory.name) / "test.db"))
        self.db = self.connect()
        self.addCleanup(self.db.close)
        initialize(self.db, self.env)
        self.db.executemany("INSERT INTO drama_admin_user VALUES(?,?,?,?,NULL)", [
            ("admin", "admin", "feishu", "{}"), ("boss", "admin", "feishu", "{}"),
            ("u1", "user", "feishu", '{"unlisted_old_flag":true}'),
            ("u2", "user", "feishu_web", '{"youtube_auto_publish":true,"tt_accounts":true}'),
            ("api", "user", "api_token", "{}"), ("old", "user", "feishu", '{"ad_material_tasks":true}'),
        ])
        self.db.commit()

    def apply(self, *entries, actor=ACTOR, action="permissions", **fields):
        return admin_access.apply(self.connect, actor, dict(action=action, entries=list(entries), **fields),
                                  self.env["normalize_user_permissions"], self.env["MODULE_PERMISSIONS"], RETIRED)

    def read(self, uid):
        return json.loads(self.db.execute("SELECT permissions_json FROM drama_admin_user WHERE user_id=?", (uid,)).fetchone()[0])

    def logs(self):
        return self.db.execute("SELECT action,target_id FROM drama_admin_audit_log ORDER BY id").fetchall()

    def test_patch_preserves_other_permissions_and_inheritance(self):
        second = change("u2", revoke=["youtube_auto_publish"],
                        expected=["tt_accounts","youtube_auto_publish","youtube_shorts"])
        self.assertEqual(self.apply(change(), second), {"updated": 2})
        self.assertTrue(self.read("u1")["tt_promotion_channels"])
        self.assertTrue(self.read("u1")["unlisted_old_flag"])
        self.assertFalse(self.read("u1")["tt_promotion_auto"])
        self.assertFalse(self.read("u2")["youtube_auto_publish"])
        self.assertTrue(self.read("u2")["youtube_shorts"])
        self.assertTrue(self.read("u2")["tt_accounts"])
        self.assertEqual(self.logs(), [("update_permissions","u1"), ("update_permissions","u2")])

    def test_conflict_rolls_back_edits_and_audits(self):
        with self.assertRaises(admin_access.AccessError) as failure:
            self.apply(change(), change("u2"))
        self.assertEqual(failure.exception.status, 409)
        self.assertEqual(self.read("u1"), {"unlisted_old_flag":True})
        self.assertEqual(self.logs(), [])

    def test_no_unexpected_grants_or_wrong_targets(self):
        for e in [change("api"),change("boss"),change("missing"),change(grant=["settings"]),
                  change(grant=["unknown"]),change(grant=["ad_material_tasks"]),change(grant=[None]),
                  change(grant=[]),change(grant="true"),change(revoke=["tt_accounts"])]:
            with self.subTest(e=e), self.assertRaises(admin_access.AccessError):
                self.apply(e)
        with self.assertRaises(admin_access.AccessError):
            self.apply(change(), change())
        self.assertEqual(self.logs(), [])
        self.apply(change("old", [], ["ad_material_tasks"], ["ad_material_tasks"]))
        self.assertFalse(self.read("old")["ad_material_tasks"])

    def test_admin_gate_checked_inside_transaction(self):
        for actor in [None, {**ACTOR,"role":"user"}, {**ACTOR,"auth_type":"api_token"}, {**ACTOR,"user_id":"u1"}]:
            with self.assertRaises(admin_access.AccessError) as failure:
                self.apply(change(), actor=actor)
            self.assertEqual(failure.exception.status,403)
        self.assertEqual(self.logs(), [])

    def test_presets_shared_snapshot_and_delete_without_user_changes(self):
        self.assertEqual(admin_access.list_presets(self.connect), [])
        with self.assertRaises(admin_access.AccessError):
            self.apply(action="delete_preset", id=1)
        created = self.apply(action="create_preset", name=" 运营 ", keys=["tt_accounts"])["preset"]
        self.assertEqual(admin_access.list_presets(self.connect),[created])
        with self.assertRaises(admin_access.AccessError):
            self.apply(action="create_preset",name="运营",keys=["tt_promotion_auto"])
        for key in ["settings","ad_control_v3","unknown"]:
            with self.assertRaises(admin_access.AccessError):
                self.apply(action="create_preset",name="invalid",keys=[key])
        self.apply(action="delete_preset",id=created["id"],actor={**ACTOR,"user_id":"boss"})
        self.assertEqual(admin_access.list_presets(self.connect),[])
        self.assertEqual(self.read("u1"), {"unlisted_old_flag":True})
        self.assertEqual([a for a,_ in self.logs()], ["create_preset","delete_preset"])

    def test_role_transitions_separate_and_preserve_default_policy(self):
        self.apply(dict(user_id="u1", role="user", new_role="admin",expected=[]), action="role")
        self.assertTrue(all(self.read("u1").values()))
        entry = dict(user_id="u1",role="admin",new_role="user",expected=list(set(self.read("u1"))-{"settings"}))
        with self.assertRaises(admin_access.AccessError):
            self.apply({**entry,"user_id":"admin"},action="role")
        with self.assertRaises(admin_access.AccessError):
            self.apply(entry,entry,action="role")
        self.apply(entry,action="role")
        self.assertFalse(any(self.read("u1").values()))

    def test_guarded_handler_and_directory(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        handler = source.split('if parsed.path == "/api/admin/users/access":')[1].split('if parsed.path == "/api/admin/users/role":')[0]
        self.assertIn("not self._require_cookie_admin() or not self._require_same_origin_json()",handler)
        self.assertIn("with JOB_DB_LOCK:",handler)
        self.assertIn("no_store=True",handler)


if __name__ == "__main__":
    unittest.main()
