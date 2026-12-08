"""Scoped GitHub-first activation and rollback of the channel authorization bridge."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import time
from urllib.request import urlopen
from contextlib import closing

BASE = "864637b5caa5c4e014380f734a0e84629a3db90e"
NATIVE_SHA = "035789c157327d4ca4b846428d429a84cc2a35bb263302ff144f2cd7e979b1a0"
SRC = Path(__file__).resolve().parents[2]
ROOT = SRC.parent
BARE = "/mnt/data-disk/tiktok-review/repo.git"
PROMO = Path("/opt/tt-promotion/current")
ACCOUNTS = Path("/opt/tt-accounts/current")
PROMO_DB = Path("/mnt/data-disk/tt-promotion/promotion.sqlite3")
ACCOUNTS_DB = Path("/mnt/data-disk/tt-accounts/state/accounts.sqlite3")
HEALTH = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
ASSETS = ("tt-accounts.html", "tt-promotion-channels.html", "tt-promotion-channels.js")
MODULES = ("features/tt_promotion/channels.py", "features/tt_promotion/http_server.py")
UNITS = ("tt-accounts.service", "tt-promotion.service", "tt-promotion-run.service")
PRESERVE = ("drama-material-api.service", "tt-post-service.service", "tt-auto-post-service.service", "tiktok-review.service")


def run(*args, **kw):
    return subprocess.check_output([str(v) for v in args], text=True, **kw).strip()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tt-auth-next")
    temp.write_bytes(data.encode() if isinstance(data, str) else data)
    temp.chmod(mode)
    os.replace(temp, path)


def point(path, dest):
    temp = path.with_name(path.name + ".tt-auth-next")
    temp.unlink(missing_ok=True)
    temp.symlink_to(dest)
    os.replace(temp, path)


def save(manifest):
    write(ROOT / "manifest.json", json.dumps(manifest, indent=2), 0o600)


def keep(manifest, path):
    path = Path(path)
    index = len(manifest["files"])
    present = path.exists()
    if present:
        write(ROOT / "before" / str(index), path.read_bytes(), 0o600)
    manifest["files"].append(dict(path=str(path), index=index, present=present,
                                  mode=path.stat().st_mode & 0o777 if present else None,
                                  before=sha(path.read_bytes()) if present else None))


def backup_db(source, name):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(ROOT / "before" / name)) as out:
            db.backup(out)
            if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Database backup failed")


def unit_state():
    return {u: run("systemctl", "show", u, "-p", "MainPID", "-p", "ActiveState") for u in PRESERVE}


def stage(commit):
    if (ROOT / "manifest.json").exists():
        raise RuntimeError("Already staged; inspect existing manifest")
    (ROOT / "before").mkdir(mode=0o700)
    before = PROMO.resolve(strict=True)
    if sha((before / "features/tt_promotion/pub_native.py").read_bytes()) != NATIVE_SHA:
        raise RuntimeError("Current native publisher changed; preserve it and inspect the delta")
    for rel in MODULES:
        expected = subprocess.check_output(["git", "--git-dir", BARE, "show", BASE + ":" + rel])
        if (before / rel).read_bytes() != expected:
            raise RuntimeError("Concurrent channel change: " + rel)
    manifest = dict(commit=commit, before_units=unit_state(), files=[],
                    promotion_before=str(before), accounts_before=str(ACCOUNTS.resolve(strict=True)), stage="preparing")
    save(manifest)
    for name in ASSETS:
        expected = subprocess.check_output(["git", "--git-dir", BARE, "show", BASE + ":static/" + name])
        for base in (Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html")):
            if (base / name).read_bytes() != expected:
                raise RuntimeError("Concurrent static change: " + str(base / name))
            keep(manifest, base / name)
    for unit in UNITS:
        keep(manifest, Path("/etc/systemd/system", unit + ".d", "tt-accounts-publisher.conf"))
    keep(manifest, "/etc/tt-accounts-publisher.env")
    save(manifest)
    for name, old in (("promotion", before), ("accounts", ACCOUNTS.resolve())):
        shutil.copytree(old, ROOT / name, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
    promo, accounts = ROOT / "promotion", ROOT / "accounts"
    for rel in (*MODULES, "features/tt_promotion/backend_auth.py"):
        write(promo / rel, (SRC / rel).read_bytes())
    native = promo / "features/tt_promotion/pub_native.py"
    old = "    executor.__dict__.update(native.executor.__dict__)\n    return executor"
    new = "    executor.__dict__.update(native.executor.__dict__)\n    from .backend_auth import wrap_executor\n    return wrap_executor(executor, path)"
    text = native.read_text()
    if text.count(old) != 1:
        raise RuntimeError("Native publisher hook differs")
    write(native, text.replace(old, new))
    # Include the same new feature package for a test against the actual composite runtime.
    for target in (promo, accounts):
        for file in (SRC / "features/tt_accounts").glob("*.py"):
            write(target / "features/tt_accounts" / file.name, file.read_bytes())
    for file in ("test_tt_promotion_channels.py", "test_tt_promotion_publishing.py"):
        write(promo / "tests" / file, (SRC / "tests" / file).read_bytes())
    write(promo / "tests/__init__.py", "")
    write(promo / "static/navigation.json", Path("/usr/share/nginx/html/navigation.json").read_bytes())
    run("python3", "-B", "-m", "unittest", "features.tt_accounts.test_accounts.AccountsTests", "features.tt_accounts.test_channel_bridge",
        "tests.test_tt_promotion_channels",
        "tests.test_tt_promotion_publishing.PublisherTest.test_one_receipt_and_independent_report_contract",
        "tests.test_tt_promotion_publishing.PublisherTest.test_other_template_receipt_never_advances_series",
        "tests.test_tt_promotion_publishing.PublisherTest.test_gpu_nested_public_id_is_bound_to_original_creator_and_receipt",
        "tests.test_tt_promotion_publishing.PublisherTest.test_pause_after_reservation_stops_the_gpu_write",
        "tests.test_tt_promotion_publishing.PublisherTest.test_delete_after_reservation_keeps_tasks_and_reconciliation",
        "-q", cwd=promo,
        env=dict(os.environ, PYTHONPATH=str(promo) + ":/opt/tiktok-review/dependencies"))
    backup_db(PROMO_DB, "promotion.sqlite3")
    backup_db(ACCOUNTS_DB, "accounts.sqlite3")
    manifest.update(stage="staged", promotion_after=str(promo), accounts_after=str(accounts),
                    modules={str(p): sha(p.read_bytes()) for p in [promo / r for r in (*MODULES, "features/tt_promotion/backend_auth.py", "features/tt_promotion/pub_native.py")]})
    save(manifest)
    print(json.dumps(dict(staged=True, commit=commit, source_preserved=True)))


def health(port):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        try:
            with urlopen("http://127.0.0.1:" + str(port) + "/health", timeout=2) as response:
                if json.load(response).get("ok"):
                    return
        except (OSError, ValueError):
            pass
        time.sleep(.5)
    raise RuntimeError("Service failed health check: " + str(port))


def worker_quiet():
    # Pause only the affected trigger; never stop an in-flight oneshot publisher.
    run("systemctl", "stop", "tt-promotion-run.timer")
    end = time.monotonic() + 50
    while run("systemctl", "show", "tt-promotion-run.service", "-p", "MainPID", "--value") != "0":
        if time.monotonic() > end:
            raise RuntimeError("Affected worker still running; no process was terminated")
        time.sleep(1)


def activate(manifest):
    if PROMO.resolve() != Path(manifest["promotion_before"]) or ACCOUNTS.resolve() != Path(manifest["accounts_before"]):
        raise RuntimeError("Runtime changed after staging")
    # Prove domain ownership before any new production task can use this provider.
    run("python3", SRC / "ops/tt-accounts/verify_media_property.py")
    baseline = ROOT / "schedulers-before.json"
    run("python3", HEALTH, "snapshot", "--lane", "tt", "--output", baseline)
    timer_active = run("systemctl", "show", "tt-promotion-run.timer", "-p", "ActiveState", "--value") == "active"
    manifest["run_timer_was_active"] = timer_active
    save(manifest)
    try:
        worker_quiet()
        # Preserve existing task providers before switching the worker's code.
        run("runuser", "-u", "tt-post", "--", "python3", "-B", "-c",
            "from features.tt_promotion.backend_auth import initialize;initialize('/mnt/data-disk/tt-promotion/promotion.sqlite3')",
            cwd=manifest["promotion_after"])
        secret_file = Path("/etc/tt-accounts-publisher.env")
        if not secret_file.exists():
            write(secret_file, "TT_ACCOUNTS_PUBLISHER_TOKEN=" + secrets.token_urlsafe(48) + "\n", 0o600)
        content = [line for line in secret_file.read_text().splitlines() if not line.startswith("TT_ACCOUNTS_VERSION=")]
        write(secret_file, "\n".join(content) + "\nTT_ACCOUNTS_VERSION=" + manifest["commit"] + "\n", 0o600)
        for unit in UNITS:
            content = "[Service]\nEnvironmentFile=/etc/tt-accounts-publisher.env\n"
            if unit == "tt-accounts.service":
                content += "Environment=TT_ACCOUNTS_VERSION=" + manifest["commit"] + "\n"
            write(Path("/etc/systemd/system", unit + ".d", "tt-accounts-publisher.conf"), content)
        point(ACCOUNTS, manifest["accounts_after"])
        point(PROMO, manifest["promotion_after"])
        for item in manifest["files"]:
            path = Path(item["path"])
            if path.name in ASSETS:
                write(path, (SRC / "static" / path.name).read_bytes())
            item["after"] = sha(path.read_bytes())
        manifest["stage"] = "activating"
        save(manifest)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", "tt-accounts.service", "tt-promotion.service")
        health(18981)
        health(18920)
    finally:
        if timer_active:
            run("systemctl", "start", "tt-promotion-run.timer")
        run("python3", HEALTH, "restore", "--baseline", baseline, "--wait-seconds", "25", "--output", ROOT / "schedulers-after.json")
    if unit_state() != manifest["before_units"]:
        raise RuntimeError("An unrelated service changed; inspect before accepting")
    manifest["stage"] = "active"
    save(manifest)
    print(json.dumps(dict(active=True, commit=manifest["commit"], restarted=["tt-accounts.service", "tt-promotion.service"], preserved=list(PRESERVE))))


def rollback(manifest, ui_only=False):
    if not ui_only:
        with closing(sqlite3.connect(ACCOUNTS_DB.as_uri() + "?mode=ro", uri=True)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='channel_publish_receipts'").fetchone()
            if exists and db.execute("SELECT 1 FROM channel_publish_receipts LIMIT 1").fetchone():
                raise RuntimeError("New-provider receipts exist. Use rollback-ui and retain the provider for receipt reconciliation.")
        if PROMO.resolve() != Path(manifest["promotion_after"]) or ACCOUNTS.resolve() != Path(manifest["accounts_after"]):
            raise RuntimeError("Later runtime preserved")
    for item in manifest["files"]:
        path = Path(item["path"])
        if ui_only and path.name not in ASSETS:
            continue
        if path.exists() and sha(path.read_bytes()) not in (item["before"], item.get("after")):
            raise RuntimeError("Later file preserved: " + str(path))
    baseline = ROOT / "rollback-schedulers-before.json"
    if not ui_only:
        run("python3", HEALTH, "snapshot", "--lane", "tt", "--output", baseline)
        timer_active = run("systemctl", "show", "tt-promotion-run.timer", "-p", "ActiveState", "--value") == "active"
    try:
        if not ui_only:
            worker_quiet()
        for item in manifest["files"]:
            path = Path(item["path"])
            if ui_only and path.name not in ASSETS:
                continue
            if item["present"]:
                write(path, (ROOT / "before" / str(item["index"])).read_bytes(), item["mode"])
            else:
                path.unlink(missing_ok=True)
        if not ui_only:
            point(PROMO, manifest["promotion_before"])
            point(ACCOUNTS, manifest["accounts_before"])
            run("systemctl", "daemon-reload")
            run("systemctl", "restart", "tt-accounts.service", "tt-promotion.service")
            health(18981)
            health(18920)
    finally:
        if not ui_only:
            if timer_active:
                run("systemctl", "start", "tt-promotion-run.timer")
            run("python3", HEALTH, "restore", "--baseline", baseline, "--wait-seconds", "25", "--output", ROOT / "rollback-schedulers-after.json")
    print("Rolled back UI" if ui_only else "Rolled back code; account grants, bindings and publishing ledgers retained")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("stage", "activate", "rollback", "rollback-ui"))
    parser.add_argument("commit")
    parser.add_argument("--release", help="Existing release root when using a newer GitHub deployment helper")
    args = parser.parse_args()
    if args.release:
        ROOT = Path(args.release).resolve(strict=True)
        if ROOT.parent != Path("/mnt/data-disk/tt-authorization-migration/releases"):
            raise RuntimeError("Unexpected migration release root")
        SRC = ROOT / "source"
    if run("findmnt", "-n", "-o", "UUID", "--target", "/mnt/data-disk") != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8" or shutil.disk_usage("/mnt/data-disk").free < 1024**3:
        raise RuntimeError("Verified data disk required")
    if ROOT.name != args.commit or (SRC / ".git-commit").read_text().strip() != args.commit:
        raise RuntimeError("Exact verified GitHub commit required")
    if args.action == "stage":
        stage(args.commit)
    else:
        manifest = json.loads((ROOT / "manifest.json").read_text())
        activate(manifest) if args.action == "activate" else rollback(manifest, args.action == "rollback-ui")
