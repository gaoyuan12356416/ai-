"""Publish the agreed future selection rules without moving any frozen run or lease."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys


TARGETS = {
    "fb": (11, 3, "296b65185f6f20be5fd6f9847b222101f759a7ff3f5e3a0b55ebb3e5b573dcf5",
           "/opt/fb-auto-post/current", "/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3"),
    "x": (9000000000007, 21, "00ec73f841a74d29c6e5a06894287c4242ec68fe2f3a0fc1b6a905cb40fe8dbf",
          "/opt/x-tag-publisher/current", "/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3"),
}
ACTOR = "codex-maintenance"
ACTOR_NAME = "Codex 模板维护"


def encoded(config):
    return json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(config):
    return hashlib.sha256(encoded(config).encode()).hexdigest()


def checked_config(lane, name, config):
    if lane == "fb":
        from features.fb_auto_posts.validation import normalize_template_payload
        payload = dict(config)
        payload.pop("material_type")  # derived by the editor's validator
        normalized = normalize_template_payload(payload)
    else:
        from features.x_auto_posts.validation import normalize_template_payload
        from features.x_auto_posts.core import _template_config_json
        normalized = normalize_template_payload(dict(config, name=name))
        normalized.pop("name")
        assert _template_config_json(normalized)[1] == digest(config)
    if normalized != config:
        raise ValueError("template normalization would change additional settings")


def run(lane, action, folder, database=None):
    tid, baseline, baseline_hash, runtime, live = TARGETS[lane]
    sys.path.insert(0, runtime)
    table = lane + "_auto_template"
    db_path = Path(database or live).resolve()
    info = json.loads((folder/"manifest.json").read_text())
    expected_runtime = Path(info["lanes"][lane]["candidate"])
    if action in ("apply","align-times") and database is None and Path(runtime).resolve() != expected_runtime:
        raise ValueError("install verified selection code before activating the new template")
    url = db_path.as_uri() + ("?mode=ro" if action=="inspect" else "?mode=rw")
    with closing(sqlite3.connect(url, uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN" if action=="inspect" else "BEGIN IMMEDIATE")
        template = db.execute(f"SELECT * FROM {table} WHERE id=?", (tid,)).fetchone()
        original = db.execute(f"SELECT * FROM {table}_version WHERE template_id=? AND version=?",
                              (tid, baseline)).fetchone()
        old = json.loads(original["config_json"])
        if digest(old) != baseline_hash or original["config_sha256"] != baseline_hash:
            raise ValueError("original immutable template differs")
        new = json.loads(original["config_json"])
        if lane=="x":
            new["metric_window_days"] = 3
        new["drama_rule"]["social_top_percent"]["percent"] = 50
        new["material_rule"]["social_top_percent"]["percent"] = 100
        current = template["current_version"]
        current_row = db.execute(f"SELECT * FROM {table}_version WHERE template_id=? AND version=?",
                                 (tid, current)).fetchone()
        current_config = json.loads(current_row["config_json"])
        if digest(current_config) != current_row["config_sha256"]:
            raise ValueError("current template hash mismatch")
        if action=="inspect":
            db.rollback()
            return dict(lane=lane, version=current, sha256=digest(current_config),
                        enabled=template["enabled"] if lane=="x" else template["status"]=="enabled",
                        days=current_config["metric_window_days"], drama=current_config["drama_rule"]["social_top_percent"],
                        material=current_config["material_rule"]["social_top_percent"])
        if action=="apply":
            desired, previous, expected = new, old, baseline
            if lane=="x" and current==baseline+2 and current_config==new:
                db.rollback()
                return dict(lane=lane, version=current, already_applied=True)
        elif action=="align-times":
            if lane!="x":
                raise ValueError("only X draws a new random plan per version")
            desired, previous, expected = new, new, baseline+1
        else:
            aligned = lane=="x" and current>=baseline+2 and db.execute(
                f"SELECT config_sha256 FROM {table}_version WHERE template_id=? AND version=?",
                (tid,baseline+2)).fetchone()[0]==digest(new)
            desired, previous, expected = old, new, baseline+(2 if aligned else 1)
        checked_config(lane, template["name"], desired)
        if current == expected+1 and current_config == desired:
            db.rollback()
            return dict(lane=lane, version=current, already_applied=True)
        if current != expected or current_config != previous:
            raise ValueError("concurrent template edit; current version retained")
        if lane=="x" and not current_row["confirmed"]:
            raise ValueError("current template confirmation differs from audited version")
        # This migration changes only future rankings. Service update_template also disables
        # the template and cancels some admitted work, which is outside this repair.
        clock = datetime.now(timezone.utc)
        now = clock.isoformat(timespec="seconds")
        version = expected+1
        if database is None:
            backup = folder/"private"/f"{lane}-v{current}.json"
            if not backup.exists():
                with backup.open("x", encoding="utf-8") as handle:
                    os.chmod(backup, 0o600)
                    json.dump(dict(template=dict(template), version=dict(current_row)), handle, ensure_ascii=False)
        if lane=="fb":
            db.execute(f"INSERT INTO {table}_version(template_id,version,config_json,config_sha256,created_by,created_at_utc) VALUES(?,?,?,?,?,?)",
                       (tid,version,encoded(desired),digest(desired),ACTOR,now))
            changed = db.execute(f"UPDATE {table} SET current_version=?,updated_at_utc=? WHERE id=? AND current_version=?",
                                 (version,now,tid,current))
        else:
            from features.x_auto_posts.core import XAutoPostStore
            # The scheduler keys random plans and caption previews by template version.
            # Preserve drawn times across a selection-only edit. A prebuilt preview
            # must first pass to its stable slot before its version can be superseded.
            day = clock.astimezone(timezone(timedelta(hours=8))).date().isoformat()
            preview = db.execute("""SELECT id FROM x_auto_run WHERE template_id=? AND template_version=?
                AND run_key GLOB 'x-auto:prep:*' AND status IN ('queued','running') AND shanghai_date>=? LIMIT 1""",
                (tid,current,day)).fetchone()
            if preview:
                raise ValueError(f"existing prepared slot {preview[0]} still owns its scheduled time")
            source_version = baseline if action=="align-times" else current
            if action=="align-times" and db.execute("""SELECT id FROM x_auto_run WHERE template_id=?
                AND template_version=? AND shanghai_date>=? LIMIT 1""",(tid,current,day)).fetchone():
                raise ValueError("a slot was already admitted under the intervening random plan")
            confirmation = dict(accepted=True,scope="x_auto_publish_template_version",confirmed_by_user_id=ACTOR,confirmed_at_utc=now)
            db.execute(f"""INSERT INTO {table}_version(template_id,version,config_json,config_sha256,confirmed,confirmation_json,
                       confirmed_by_user_id,confirmed_by_name,confirmed_at_utc,created_by_user_id,created_by_name,created_at)
                       VALUES(?,?,?,?,1,?,?,?,?,?,?,?)""",
                       (tid,version,encoded(desired),digest(desired),encoded(confirmation),ACTOR,ACTOR_NAME,now,ACTOR,ACTOR_NAME,now))
            db.execute("""INSERT INTO x_auto_random_plan(template_id,template_version,shanghai_date,publish_times_json,plan_sha256,created_at)
                SELECT template_id,?,shanghai_date,publish_times_json,plan_sha256,? FROM x_auto_random_plan
                WHERE template_id=? AND template_version=? AND shanghai_date>=?""", (version,now,tid,source_version,day))
            changed = db.execute(f"""UPDATE {table} SET current_version=?,updated_by_user_id=?,updated_by_name=?,updated_at=?
                                    WHERE id=? AND current_version=?""", (version,ACTOR,ACTOR_NAME,now,tid,current))
            XAutoPostStore._event(db,event_type="template_updated",created_at=now,
                details=dict(template_id=tid,from_version=current,version=version,confirmed=True,maintenance="repost_selection"))
        if changed.rowcount != 1:
            raise ValueError("template revision no longer current")
        db.commit()
        return dict(lane=lane,version=version,sha256=digest(desired),action=action)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("apply","align-times","rollback","inspect"))
    parser.add_argument("lane", choices=TARGETS)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--fixture-db", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.lane,args.action,args.folder,args.fixture_db),ensure_ascii=False))
