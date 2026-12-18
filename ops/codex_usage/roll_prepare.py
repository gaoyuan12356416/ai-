#!/usr/bin/env python3
"""Drain CPU preparation children individually. No change to publish workers or capacity."""
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

NODE = Path("/mnt/data-disk/pipeline-node-io-20261211/worker/candidate")
DB = "/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3"
SERVICE = "pipeline-node-cpu-main.service"


def parent_pid():
    return int(subprocess.check_output(["systemctl", "show", SERVICE, "-p", "MainPID", "--value"]))


def identity(pid, parent):
    root = Path("/proc") / str(pid)
    try:
        stat = (root/"stat").read_text().rsplit(")", 1)[1].split()
        if int(stat[1]) != parent or (root/"cwd").resolve() != NODE:
            return
        caught = int((root/"status").read_text().split("SigCgt:")[1].split()[0], 16)
        if caught & (1 << (signal.SIGTERM - 1)):
            return stat[19]
    except (FileNotFoundError, ProcessLookupError):
        pass


def workers(parent):
    live = {}
    with closing(sqlite3.connect("file:" + DB + "?mode=ro", uri=True, timeout=3)) as db:
        for wid,pid in db.execute("""SELECT worker_id,pid FROM pipeline_worker
                 WHERE node_id='cpu-main' AND stage='prepare' AND draining=0
                 ORDER BY last_seen_at DESC LIMIT 80"""):
            if not wid.startswith("cpu-main-prepare-"):
                continue
            slot = wid.rsplit("-", 1)[0]
            start = identity(pid, parent)
            if start:
                live.setdefault(slot, (pid,start,wid))
    return live


def run(record):
    actual = subprocess.check_output(["git","hash-object",str(NODE/"features/pipeline_dispatch/worker.py")]).decode().strip()
    if actual != "38901e5869107f96a6105978232cfe5bcd367151":
        raise RuntimeError("check the new worker drain handler before rotating")
    parent = parent_pid()
    if parent < 2:
        raise RuntimeError("CPU node not running")
    if record.exists():
        previous = json.loads(record.read_text())
        if previous["parent"] != parent:
            raise RuntimeError("node has already changed")
        old = previous["slots"]
    else:
        old = workers(parent)
        if not old:
            raise RuntimeError("no registered CPU preparation children")
        record.write_text(json.dumps({"parent":parent, "slots":old}))
    for slot, values in sorted(old.items()):
        pid, start, wid = values
        if parent != parent_pid():
            raise RuntimeError("CPU node changed during rotation")
        if workers(parent).get(slot) != (pid, start, wid) or identity(pid, parent) != start:
            print(slot, "already changed or draining", flush=True)
            continue
        print(slot, "request graceful drain", pid, flush=True)
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 1500
        while time.monotonic() < deadline:
            time.sleep(2)
            now = workers(parent).get(slot)
            if now and now[2] != wid and not identity(pid, parent):
                print(slot, "registered", now[0], flush=True)
                break
        else:
            raise RuntimeError("check worker progress; no forced exit")
    print("live prepare", {k:v[0] for k,v in workers(parent).items()}, flush=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]))
