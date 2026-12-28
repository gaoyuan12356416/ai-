"""One scheduled run on the CPU. Rehearsal can only write to the check directory."""

import os, json, time, datetime as dt, hashlib, subprocess, sys, uuid
from pathlib import Path
from snapshot import collect, quality
from brief import assess

HERE = Path(__file__).resolve().parent
ROOT = Path("/mnt/data-disk/cpu-codex-review-20261231")


def bj(day, hour):
    return int(dt.datetime.fromisoformat(f"2026-12-{day}T{hour}:00+08:00").timestamp())


PRIOR = (bj(25, "12:33"), bj(28, "12:33"))
POST = (bj(28, "12:34"), bj(31, "12:34"))
DUE = bj(31, "12:40")
KEY = str(uuid.uuid5(uuid.NAMESPACE_URL, "cpu-codex-review-20261231:private:v1"))


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def atomic(p, data):
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    if os.name != "posix":
        return
    fd = os.open(str(p.parent), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sdk(*args):
    p = subprocess.run(
        ["/usr/bin/node", str(HERE / "deliver.mjs"), *args], capture_output=True, timeout=75, cwd=ROOT
    )
    return json.loads(p.stdout.splitlines()[-1])


def deliver(folder, send=sdk):
    path = folder / "delivery.json"
    prior = json.loads(path.read_bytes()) if path.exists() else {}
    if prior.get("status") == "sent":
        print("already delivered")
        return 0
    if prior and prior.get("status") not in ("rejected", "not_started"):
        print("prior delivery unconfirmed, manual read-back required")
        return 70
    record = dict(
        uuid=KEY,
        status="sending",
        sha256=digest(folder / "report.json"),
        at=int(time.time()),
        attempt=prior.get("attempt", 0) + 1,
    )
    atomic(path, record)
    try:
        out = send("send", KEY)
        if out.get("result") == "sent" and out.get("message_id"):
            record.update(status="sent", message_id=out["message_id"])
        elif out.get("result") in ("rejected", "not_started"):
            record.update(status=out["result"], code=out.get("code"))
        else:
            record["status"] = "unknown"
    except Exception:
        record["status"] = "unknown"
    atomic(path, record)
    print("delivery", record["status"], "attempt", record["attempt"], "code", record.get("code"))
    return {"sent": 0, "unknown": 70}.get(record["status"], 1)


def baseline():
    path = ROOT / "data/before.json"
    if digest(path) != (ROOT / "data/before.sha256").read_text().split()[0]:
        raise RuntimeError("baseline file mismatch")
    before = json.loads(path.read_bytes())
    if (before["start"], before["end"]) != PRIOR:
        raise RuntimeError("wrong comparison window")
    return before


def make(folder, start, end, preview):
    before = baseline()
    after = collect(start, end)
    if not after["report"].get("total_tokens") and after["report"].get("warnings"):
        raise RuntimeError("all sources missing")
    card, detail = assess(before, after, quality(*PRIOR), quality(start, end), preview)
    atomic(folder / "window.json", after)
    atomic(folder / "analysis.json", detail)
    atomic(folder / "report.json", card)
    print(
        "window",
        start,
        end,
        "total",
        after["report"]["total_tokens"],
        "quota segments",
        len(detail["after"]["quota"]),
        "gap count",
        len(after["gaps"]),
        "sections",
        len(card["elements"]),
        "bytes",
        (folder / "report.json").stat().st_size,
    )


def run(action):
    if action == "probe":
        ok = sdk("probe").get("result") == "reachable"
        print("private delivery binding verified" if ok else "verify recipient")
        return 0 if ok else 1
    if action in ("rehearse", "replay"):
        folder = ROOT / "logs" / action
        folder.mkdir(mode=0o700, exist_ok=True)
        start, end = PRIOR if action == "replay" else (POST[0], min(POST[1], int(time.time()) - 2))
        if end <= start:
            raise ValueError("no preview data")
        make(folder, start, end, True)
        return 0
    if action != "run":
        return 2
    if time.time() < DUE:
        print("not due, no action")
        return 0
    import fcntl

    folder = ROOT / "state"
    with (folder / "run.lock").open("a") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not (folder / "report.json").exists():
            make(folder, *POST, False)
        return deliver(folder)


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) != 2:
        raise SystemExit(2)
    try:
        raise SystemExit(run(sys.argv[1]))
    except Exception as exc:
        print("report error", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
