"""Stage the manual publish feature onto the current composite services and switch only the affected files."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import NamedTemporaryFile
import time
from urllib.request import urlopen

BASE = Path("/mnt/data-disk/tt-promotion-releases")
MAIN = Path("/root/drama_material_service")
PUBLIC = Path("/usr/share/nginx/html")
LINKS = {"accounts": Path("/opt/tt-accounts/current"), "promotion": Path("/opt/tt-promotion/current")}
HEALTH = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
REPO = "/root/codex_repos/ai-.git"


def run(*args, **options):
    return subprocess.run(args, check=True, **options)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def replace(path, source):
    if source is None:
        path.unlink(missing_ok=True)
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def switch_link(link, target):
    nxt = link.with_name("manual-publish.next")
    nxt.unlink(missing_ok=True)
    nxt.symlink_to(target)
    os.replace(nxt, link)


def stage(root, sha):
    src = root / "source"
    backups = root / "backup"
    backups.mkdir(mode=0o700)
    files = root / "staged"
    files.mkdir()
    prior = {k: str(v.resolve()) for k, v in LINKS.items()}
    for name, old in prior.items():
        shutil.copytree(old, root / name, symlinks=True)

    def parent_bytes(path):
        return subprocess.check_output(["git", "--git-dir=" + REPO, "show", sha + "^:" + path])

    def expect_base(target, path):
        if target.read_bytes() != parent_bytes(path):
            raise RuntimeError("Concurrent or divergent deployed source: " + str(target))

    for name in ("channel_bridge.py", "routes.py", "service.py", "manual.py", "manual_web.py"):
        rel = "features/tt_accounts/" + name
        target = root / "accounts" / rel
        if name.startswith("manual"):
            if target.exists():
                raise RuntimeError("Manual module already present")
        else:
            expect_base(target, rel)
        shutil.copy2(src / rel, target)
    (root / "accounts/auth-followers-version.env").write_text("TT_ACCOUNTS_VERSION=" + sha + "\n")
    rel = "features/tt_promotion/http_server.py"
    patch = subprocess.check_output(["git", "--git-dir=" + REPO, "diff", sha + "^", sha, "--", rel])
    run("git", "apply", "--check", "-", cwd=root / "promotion", input=patch)
    run("git", "apply", "-", cwd=root / "promotion", input=patch)
    shutil.copy2(
        src / "features/tt_promotion/personal_check.py",
        root / "promotion/features/tt_promotion/personal_check.py",
    )
    plan = {}

    def add(target, source):
        idx = str(len(plan))
        old = backups / idx
        new = files / idx
        if target.exists():
            shutil.copy2(target, old)
        shutil.copy2(source, new)
        plan[str(target)] = {"idx": idx, "before": digest(old), "after": digest(new)}

    for name in ("routes.py", "manual_web.py"):
        rel = "features/tt_accounts/" + name
        target = MAIN / rel
        if name == "routes.py":
            expect_base(target, rel)
        elif target.exists():
            raise RuntimeError("Existing manual bridge")
        add(target, src / rel)
    conf = Path("/etc/nginx/default.d/tt-accounts.conf")
    expect_base(conf, "ops/tt-accounts/tt-accounts.conf")
    add(conf, src / "ops/tt-accounts/tt-accounts.conf")
    newnav = json.loads((src / "static/navigation.json").read_text())
    item = next(i for g in newnav for i in g.get("items", []) if i["key"] == "ttManualPublish")
    for folder in (MAIN / "static", PUBLIC):
        for p in sorted((src / "static").glob("tt-manual-publish.*")):
            dest = folder / p.name
            if dest.exists():
                raise RuntimeError("Existing manual UI: " + str(dest))
            add(dest, p)
        dest = folder / "navigation.json"
        nav = json.loads(dest.read_text())
        group = next(g for g in nav if any(v.get("key") == "ttAccounts" for v in g.get("items", [])))
        if any(i.get("key") == item["key"] for g in nav for i in g.get("items", [])):
            raise RuntimeError("Manual navigation already exists")
        pos = next(i for i, v in enumerate(group["items"]) if v.get("key") == "ttAccounts")
        group["items"].insert(pos + 1, item)
        out = files / ("nav-" + str(len(plan)))
        out.write_text(json.dumps(nav, indent=2, ensure_ascii=False) + "\n")
        out.chmod(0o644)
        add(dest, out)
    for path in (root / "accounts/features/tt_accounts", root / "promotion/features/tt_promotion"):
        run("python3", "-m", "compileall", "-q", str(path))
    (root / "manifest.json").write_text(json.dumps({"prior": prior, "files": plan, "sha": sha}, indent=2))
    print("staged", sha, flush=True)


def healthy(url):
    for _ in range(60):
        try:
            with urlopen(url, timeout=3) as res:
                return json.load(res)
        except (OSError, ValueError):
            time.sleep(1)
    raise RuntimeError("Health endpoint unavailable: " + url)


def switch(root, activate):
    m = json.loads((root / "manifest.json").read_text())
    mode = "activate" if activate else "rollback"
    for name, link in LINKS.items():
        expected = m["prior"][name] if activate else str(root / name)
        if str(link.resolve()) != expected:
            raise RuntimeError("Runtime changed: " + str(link))
    for target, meta in m["files"].items():
        if digest(Path(target)) != meta["before" if activate else "after"]:
            raise RuntimeError("Live file changed: " + target)
    timer = "tt-promotion-run.timer"
    timer_active = subprocess.run(["systemctl", "is-active", "--quiet", timer]).returncode == 0

    def schedules(action):
        for lane in ("tt", "youtube"):
            base = root / (mode + "-" + lane + ".json")
            args = ["python3", HEALTH, action, "--lane", lane]
            if action == "snapshot":
                args += ["--output", str(base)]
            else:
                args += [
                    "--baseline",
                    str(base),
                    "--wait-seconds",
                    "25",
                    "--output",
                    str(root / (mode + "-" + lane + "-after.json")),
                ]
            with (root / (mode + "-" + lane + "-" + action + ".log")).open("w") as out:
                run(*args, stdout=out, stderr=subprocess.STDOUT)
        if action == "restore" and timer_active:
            run("systemctl", "start", timer)

    def install(forward):
        for target, meta in m["files"].items():
            source = root / ("staged" if forward else "backup") / meta["idx"]
            replace(Path(target), source if source.exists() else None)
        for name, link in LINKS.items():
            switch_link(link, root / name if forward else m["prior"][name])
        run("nginx", "-t")
        for svc in ("tt-promotion", "tt-accounts", "drama-material-api"):
            run("systemctl", "restart", svc)
        run("systemctl", "reload", "nginx")
        ver = healthy("http://127.0.0.1:18981/health")
        if forward and ver.get("version") != m["sha"]:
            raise RuntimeError("Wrong accounts version")
        healthy("http://127.0.0.1:18920/health")
        healthy("http://127.0.0.1:8787/api/ui/topbar")

    schedules("snapshot")
    try:
        install(activate)
        schedules("restore")
    except Exception:
        if activate:
            install(False)
            schedules("restore")
        raise
    print(mode, "verified", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("stage", "activate", "rollback"))
    p.add_argument("directory", type=Path)
    p.add_argument("--sha")
    args = p.parse_args()
    root = args.directory.resolve()
    if root.parent != BASE or not root.name.startswith("20261211-manual-"):
        raise ValueError("Unexpected release path")
    with (BASE / "promotion-update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "stage":
            stage(root, args.sha)
        else:
            switch(root, args.action == "activate")
