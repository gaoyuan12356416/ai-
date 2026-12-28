"""Switch only CPU copy-meter versions recorded in this deployment's manifest."""
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

ROOT = Path.cwd()
rec = json.loads((ROOT / "manifest.json").read_text())
FB = "story-copy-worker.service"
AD = "drama-ad-copy-worker.service"
TT = "tt-promotion-copy.service"
CAPTIONS = "/mnt/data-disk/story-copy/captions.sqlite3"


def system(*args):
    return subprocess.check_output(["systemctl", *args], text=True).strip()


def state(unit, prop="ActiveState"):
    return system("show", unit, "-p", prop, "--value")


def note(action, **fields):
    item = dict(at=time.time(), action=action, **fields)
    with (ROOT / "logs/switch.jsonl").open("a") as f:
        print(json.dumps(item), file=f)
    print(item, flush=True)


def check(k):
    m = rec[k]
    cur = Path(m["link"]).resolve(strict=True)
    if k == "tt" and Path(m["link"]).parent.resolve() != Path("/mnt/data-disk/tt-promotion-releases/20261227-queue/runtime/features"):
        raise RuntimeError("TT runtime changed")
    if str(cur) not in (m["old"], m["new"]):
        raise RuntimeError("newer deployment " + k)
    for side, sha in [("old", "before"), ("new", "after")]:
        p = Path(m[side]) / m["rel"]
        if hashlib.sha256(p.read_bytes()).hexdigest() != m[sha]:
            raise RuntimeError("source drift " + str(p))
    return "new" if str(cur) == m["new"] else "old"


def point(k, side):
    if check(k) == side:
        return
    m = rec[k]
    link = Path(m["link"])
    tmp = link.with_name(link.name + ".copy-meter-" + str(os.getpid()))
    os.symlink(m[side], tmp)
    os.replace(tmp, link)
    note("link", key=k, version=side)


def stop_idle_fb():
    # The write transaction prevents a new generation claim between inspection
    # and stop. Active batches always run to completion, with no deadline.
    while True:
        with closing(sqlite3.connect("file:" + CAPTIONS + "?mode=rw", uri=True, timeout=.5)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                busy = db.execute("SELECT 1 FROM batches WHERE finished IS NULL LIMIT 1").fetchone()
                busy = busy or db.execute("SELECT 1 FROM jobs WHERE state='generating' LIMIT 1").fetchone()
                if not busy:
                    last = db.execute("SELECT max(id) FROM batches").fetchone()[0]
                    system("stop", FB)
                    note("fb_idle", last_batch=last)
                    return
            except sqlite3.OperationalError as err:
                if "locked" not in str(err):
                    raise
            finally:
                db.rollback()
        time.sleep(.5)


def worker(k, unit, side):
    previous = check(k)
    if previous == side:
        return
    initial = state(unit)
    if initial not in ("active", "inactive"):
        raise RuntimeError(unit + " transitioning")
    if initial == "active":
        note("drain", unit=unit, pid=state(unit, "MainPID"))
        if k == "fb":
            stop_idle_fb()
        else:
            # SIGTERM is handled by the main process's done event. Mixed mode
            # with an infinite timeout preserves the current provider process.
            if state(unit, "KillMode") != "mixed" or state(unit, "TimeoutStopUSec") != "infinity":
                raise RuntimeError("ad graceful-stop contract changed")
            system("stop", unit)
    try:
        point(k, side)
    finally:
        if initial == "active":
            system("start", unit)
    if initial == "active":
        time.sleep(1)
        if state(unit) != "active":
            raise RuntimeError(unit + " did not start")
        note("active", unit=unit, pid=state(unit, "MainPID"))


def change(mode):
    os.umask(0o077)
    if subprocess.check_output(["findmnt", "-T", str(ROOT), "-no", "UUID"], text=True).strip() != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("missing data disk")
    side = "new" if mode == "activate" else "old"
    for k in rec:
        check(k)
    if side == "new":
        sys.path.insert(0, str(ROOT / "report"))
        from features import codex_meter
        for k in ("story", "ad"):
            codex_meter.initialize(codex_meter.LEDGERS[k])
            os.chmod(codex_meter.LEDGERS[k], 0o600)
    note(mode, timer=state("tt-promotion-copy.timer"), tt=state(TT))
    if side == "old":
        worker("ad", AD, side)
    worker("fb", FB, side)
    if side == "new":
        worker("ad", AD, side)
    # TT is a oneshot. Its timer and all publishing owners stay running.
    if check("tt") != side:
        while state(TT) in ("active", "activating", "deactivating"):
            time.sleep(1)
        point("tt", side)
    point("report", side)
    note("done", mode=mode, timer=state("tt-promotion-copy.timer"),
         versions={key: check(key) for key in rec})


if __name__ == "__main__":
    if sys.argv[1:] not in (["activate"], ["rollback"]):
        raise SystemExit("run from deployment directory with activate or rollback")
    change(sys.argv[1])
