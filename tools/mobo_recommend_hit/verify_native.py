"""Exercise the installed native handlers against disposable queues without network writes."""
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

import channel as c


def check_fb(path, body, actor):
    from features.fb_auto_posts.candidate_pool import publish
    from features.fb_auto_posts.core import ActorScope
    from features.fb_auto_posts import client

    def connect():
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        return con
    with connect() as con:
        con.executescript("""
        CREATE TABLE fb_auto_due_slot(id INTEGER PRIMARY KEY, template_id,template_version,
            slot_key,planned_publish_at_utc,status,trigger_type,created_at_utc,updated_at_utc,
            candidate_json,run_id,error_code, UNIQUE(template_id,slot_key));
        CREATE TABLE fb_auto_run(id INTEGER PRIMARY KEY,template_id,slot_key,config_json,
            queued_tasks,skipped_tasks,total_pages);""")
    store = SimpleNamespace(_lock=Lock(), connect=connect, now_fn=lambda: c.datetime.now(c.timezone.utc),
                            _template_row=lambda *_: {"current_version": body["expected_version"]})
    runtime = SimpleNamespace(store=store, executor=SimpleNamespace(live_enabled=True), prebuild_enabled=True)

    def local_request(method, url, **params):
        assert method == "POST" and url.endswith("/api/admin/fb-auto-publish/templates/9/run-now")
        payload = dict(params["json"])
        scope = ActorScope.from_payload(payload.pop("_actor"))
        result = publish(runtime, c.TEMPLATES["fb"], scope, payload)
        return SimpleNamespace(status_code=200, content=json.dumps(result).encode())

    with patch.object(c, "FB", path), patch.object(client.requests.Session, "request", side_effect=local_request):
        send = c.sender("fb", actor)
        first, second = send(body), send(body)
        assert first["due_slot_id"] == second["due_slot_id"] and second["idempotent"]
        return c.receipt_rows("fb", c.day_now(), body["operation_id"])


def check_x(path, body, actor):
    from features.x_tag_publish.submissions import Submissions
    with patch.object(c, "SUB", path):
        Submissions(path).initialize()
        send = c.sender("x", actor)
        first, second = send(body), send(body)
        assert first["submission_id"] == second["submission_id"]
        return c.receipt_rows("x", c.day_now(), body["idempotency_key"])


def main(lane):
    sys.path.insert(0, "/opt/fb-auto-post/current" if lane == "fb" else "/opt/x-tag-publisher/current")
    actor, version = c.profile(lane)
    ids = ["XEY80008", "XD5120"]
    op = c.operation(lane, c.day_now(), ids)
    body = c.payload(lane, version, op, ids)
    with TemporaryDirectory(dir="/mnt/data-disk/mobo-recommend-hit") as tmp:
        path = Path(tmp) / "test.sqlite3"
        check = check_fb if lane == "fb" else check_x
        records = check(path, body, actor)
        assert list(records) == [op]
        assert records[op]["ids"] == ids and records[op]["owner"] == actor["user_id"]
        print(lane, c.TEMPLATES[lane], version, "isolated queue: two accepts, one matching receipt")


if __name__ == "__main__":
    main(sys.argv[1])
