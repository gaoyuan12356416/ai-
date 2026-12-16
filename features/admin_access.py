"""Transactional edits for the Feishu user directory. Presets are snapshots, not roles."""
import json
import sqlite3
from contextlib import closing


class AccessError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _has_presets(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drama_admin_preset'").fetchone()


def list_presets(connect):
    with closing(connect()) as db:
        if not _has_presets(db):
            return []
        return [
            {"id": row[0], "name": row[1], "keys": json.loads(row[2])}
            for row in db.execute("SELECT id, name, keys_json FROM drama_admin_preset ORDER BY id DESC")
        ]


def _audit(db, actor, action, target_type, target_id, detail):
    db.execute(
        """INSERT INTO drama_admin_audit_log
           (actor_user_id,actor_name,action,target_type,target_id,detail_json,created_at)
           VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
        (actor["user_id"], actor.get("name", ""), action, target_type, str(target_id),
         json.dumps(detail, ensure_ascii=False)),
    )


def _keys(values, allowed):
    if not isinstance(values, list) or any(type(k) is not str or k not in allowed for k in values):
        raise AccessError("权限目录不匹配，请刷新页面后重新选择。")
    return set(values)


def _preset(db, actor, data, grantable):
    if data["action"] == "create_preset":
        name = data.get("name")
        keys = sorted(_keys(data.get("keys"), grantable))
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or not keys:
            raise AccessError("请填写 1 至 40 字的方案名，并选择至少一项可用权限。")
        name = name.strip()
        db.execute("""CREATE TABLE IF NOT EXISTS drama_admin_preset (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
            keys_json TEXT NOT NULL)""")
        try:
            preset_id = db.execute("INSERT INTO drama_admin_preset(name,keys_json) VALUES (?,?)",
                                   (name, json.dumps(keys))).lastrowid
        except sqlite3.IntegrityError as exc:
            raise AccessError("已有同名方案，请换个名称。", 409) from exc
    else:
        preset_id = data.get("id")
        if type(preset_id) is not int or not 0 < preset_id < 2**63:
            raise AccessError("请选择要删除的方案。")
        row = _has_presets(db) and db.execute(
            "SELECT name,keys_json FROM drama_admin_preset WHERE id=?", (preset_id,)
        ).fetchone()
        if not row:
            raise AccessError("方案已被删除，请刷新页面。", 409)
        name, keys = row[0], json.loads(row[1])
        db.execute("DELETE FROM drama_admin_preset WHERE id=?", (preset_id,))
    result = {"id": preset_id, "name": name, "keys": keys}
    _audit(db, actor, data["action"], "permission_preset", preset_id, result)
    return {"preset": result}


def _user(db, actor, entry, action, normalize, editable, grantable):
    uid = entry["user_id"]
    row = db.execute("""SELECT role,permissions_json FROM drama_admin_user
                        WHERE user_id=? AND last_source LIKE 'feishu%'""", (uid,)).fetchone()
    if not row or row[0] not in ("user", "admin") or row[0] != entry.get("role"):
        raise AccessError("用户或角色已变化，本次未保存。请刷新后再试。", 409)
    old = normalize(row[1], row[0])
    current = {k for k in editable if old[k]}
    if _keys(entry.get("expected"), editable) != current:
        raise AccessError("其他管理员已修改权限，本次未保存。请刷新后重新核对。", 409)

    if action == "role":
        role = entry.get("new_role")
        if uid == actor["user_id"] or role not in ("user", "admin") or role == row[0]:
            raise AccessError("角色变更无效，不能变更自己的角色。")
        # Match the original role transition: demotion starts from ordinary user defaults.
        db.execute("""UPDATE drama_admin_user SET role=?,permissions_json=?,updated_at=CURRENT_TIMESTAMP
                      WHERE user_id=?""", (role, json.dumps(normalize({}, role)), uid))
        _audit(db, actor, "update_role", "user", uid,
               {"role": role, "previous_role": row[0], "previous_keys": sorted(current)})
        return

    if row[0] != "user":
        raise AccessError("管理员拥有全部权限，不参与模块调整。")
    add = _keys(entry.get("grant"), grantable)
    remove = _keys(entry.get("revoke"), editable)
    if not (add or remove) or add & current or not remove <= current:
        raise AccessError("请仅提交有变化的权限。")
    # Materialize inherited permissions before patching. Preserve unrecognized historical keys.
    try:
        raw = json.loads(row[1] or "{}")
        if not isinstance(raw, dict):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise AccessError("存在权限记录格式异常的用户，本次未保存。", 409) from exc
    updated = dict(old)
    for key in add | remove:
        updated[key] = key in add
    db.execute("""UPDATE drama_admin_user SET permissions_json=?,updated_at=CURRENT_TIMESTAMP
                  WHERE user_id=?""", (json.dumps({**raw, **updated}, ensure_ascii=False), uid))
    _audit(db, actor, "update_permissions", "user", uid,
           {"permissions": updated, "grant": sorted(add), "revoke": sorted(remove)})


def apply(connect, actor, data, normalize, modules, retired):
    if not actor or actor.get("role") != "admin" or actor.get("auth_type") == "api_token":
        raise AccessError("仅管理员可操作。", 403)
    if not isinstance(data, dict) or data.get("action") not in ("permissions", "role", "create_preset", "delete_preset"):
        raise AccessError("未知操作。")
    action = data["action"]
    editable = set(modules) - {"settings"}
    grantable = editable - set(retired)
    with closing(connect()) as db, db:
        # Keep the role check, the full preview comparison, edits and audit in one writer transaction.
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM drama_admin_user WHERE user_id=? AND role='admin'",
                          (actor.get("user_id"),)).fetchone():
            raise AccessError("管理员权限已变化，请刷新页面。", 403)
        if action in ("create_preset", "delete_preset"):
            return _preset(db, actor, data, grantable)
        entries = data.get("entries")
        if not isinstance(entries, list) or not entries or (action == "role" and len(entries) != 1):
            raise AccessError("请选择要调整的用户，角色仅支持单人操作。")
        seen = set()
        for entry in entries:
            uid = entry.get("user_id") if isinstance(entry, dict) else None
            if not isinstance(uid, str) or not uid.strip() or uid in seen:
                raise AccessError("用户无效或重复。")
            seen.add(uid)
            _user(db, actor, entry, action, normalize, editable, grantable)
        return {"updated": len(seen)}
