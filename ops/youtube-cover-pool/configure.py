"""Configure only the dedicated node through the existing coordinator API."""
import argparse
import json
import os
import pwd
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "youtube-cover-lane"))
from deploy import request, service_env

ROOT = Path("/mnt/data-disk/youtube-cover-pool")
NODE = "cpu-youtube-covers"
COORDINATOR = "http://127.0.0.1:18846"
CAPS = ["backend:cpu", "prepare:youtube", "youtube_prepare"]


def lookup(database, query, args=()):
    with sqlite3.connect("file:" + database + "?mode=ro", uri=True) as conn:
        return conn.execute(query, args).fetchall()


def credential(actor, internal):
    path = ROOT / "private/credentials.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved["node_id"] != NODE:
            raise RuntimeError("Credential identity mismatch")
        return saved
    enrollment = request("/internal/pipeline-monitor/nodes/enroll", {"label": NODE, "actor": actor}, internal)
    saved = request("/internal/pipeline/nodes/enroll", {"node_id": NODE, "coordinator_url": COORDINATOR}, enrollment["token"])
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(saved, f)
        f.flush()
        os.fsync(f.fileno())
        owner = pwd.getpwnam("pipeline-worker")
        os.fchown(f.fileno(), owner.pw_uid, owner.pw_gid)
    return saved


def configure(prepare):
    ids = lookup("/root/drama_material_service/data/drama_material_jobs.sqlite3",
                 "SELECT user_id FROM drama_admin_user WHERE name=? AND role='admin' AND status='active'", ("郜远",))
    if len(ids) != 1:
        raise RuntimeError("Cannot resolve the requesting administrator")
    actor = {"user_id": ids[0][0], "is_admin": True}
    internal = service_env("pipeline-coordinator.service")["PIPELINE_DISPATCH_INTERNAL_TOKEN"]
    if prepare:
        saved = credential(actor, internal)
        request("/internal/pipeline/nodes/register", {"node_id": NODE, "capabilities": CAPS,
                "metrics": {"cpu_count": 4, "backend": "cpu"}}, saved["node_token"])
    for stage, count in (("publish", 0), ("prepare", prepare)):
        version, raw = lookup("/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3",
                              "SELECT version,config_json FROM pipeline_config WHERE id=1")[0]
        pool = json.loads(raw)["hosts"][NODE][stage]
        if pool.get("scaling_mode") == "manual" and pool["ceiling"] == pool["target"] == count:
            continue
        request("/internal/pipeline-monitor/capacity", {"actor": actor, "expected_version": version,
                "host_id": NODE, "stage": stage, "max_workers": count, "scaling_mode": "manual"}, internal)
    print(f"{NODE}: prepare={prepare} publish=0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("prepare", type=int, choices=(0, 4))
    configure(parser.parse_args().prepare)
