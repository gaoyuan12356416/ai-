"""GitHub-first scoped FB Excel episode deployment; rollback retains ledgers."""
import argparse
from contextlib import closing
import difflib
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
BASE = "83ddbd8c"
PYTHON = ["features/fb_video_publish/" + name + ".py" for name in
          ("core", "excel", "links", "sources", "material_identity", "episode_media", "episode_sources")]
ADDITIONS = set(PYTHON[-3:])
STATIC = ["static/" + name for name in ("fb-excel-publish.js", "fb-video-publish.js", "fb-pages.html",
                                      "fb-video-publish.html", "fb-video-publish-records.html")]
GPU = "features/fb_gpu/prepare_worker.py"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).is_file() else ""


def patched(path, relative):
    new = (SOURCE / relative).read_bytes()
    if relative in ADDITIONS:
        if path.exists() and path.read_bytes() != new:
            raise RuntimeError("additive_module_changed:" + str(path))
        return new
    old = subprocess.check_output(["git", "-C", str(SOURCE), "show", BASE + ":" + relative]).decode()
    current = path.read_text()
    if relative.endswith(".html"):
        current, count = re.subn(r'(/fb-video-publish\.js)(?:\?[^"\']*)?', r'\1?v=20261130-episode-v1', current)
        assert count == 1, "component_loader_missing:" + str(path)
        return current.encode()
    if relative == GPU:
        # Preserve each node's later Page-pool and rendering-profile overlays.
        before = "parsed.hostname.lower() not in config.allowed_source_hosts"
        after = '(' + before + ' and not (parsed.hostname == "img.tianmai.cn" and parsed.port in (None, 443)))'
        assert current.count(before) == 1 and after in new.decode(), "gpu_source_policy_changed"
        return current.replace(before, after, 1).encode()
    a, b = old.splitlines(keepends=True), new.decode().splitlines(keepends=True)
    for group in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_grouped_opcodes(2):
        before = "".join(a[group[0][1]:group[-1][2]])
        after = "".join(b[group[0][3]:group[-1][4]])
        if not before or current.count(before) != 1:
            raise RuntimeError("patch_context_changed:" + str(path))
        current = current.replace(before, after, 1)
    return current.encode()


def source_commit():
    from scripts.deploy_pipeline_runtime import verify_source
    return verify_source(SOURCE, "HEAD")


def external(folder, info, path, content):
    old, new = (folder / ("external-%s.%s" % (len(info["static"]), suffix)) for suffix in ("old", "new"))
    if path.exists():
        shutil.copy2(path, old)
    new.write_bytes(content)
    info["static"][str(path)] = dict(before=sha(path), after=hashlib.sha256(content).hexdigest(),
                                    backup=str(old), next=str(new))


def prepare(folder):
    from scripts import deploy_hit_drama as release
    from scripts.deploy_pipeline_runtime import preserve_tree_owners
    commit = source_commit()
    assert release.run("findmnt", "-rn", "-o", "UUID", "--mountpoint", "/mnt/data-disk") == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8"
    current, _, db = release.settings("fb")
    previous, candidate = current.resolve(), folder / "candidate"
    folder.mkdir(parents=True, exist_ok=False)
    folder.chmod(0o755)
    shutil.copytree(previous, candidate, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
    preserve_tree_owners(previous, candidate)
    info = dict(platform="fb", commit=commit, source=str(SOURCE), previous=str(previous), candidate=str(candidate),
                files={}, static={}, status="prepared")
    for name in PYTHON + STATIC:
        data = patched(previous / name, name)
        if name.endswith(".py"):
            compile(data, name, "exec")
        release.atomic(candidate / name, data)
        info["files"][name] = dict(before=sha(previous / name), after=sha(candidate / name))
        external(folder, info, Path("/root/drama_material_service") / name,
                 patched(Path("/root/drama_material_service") / name, name))
        if name in STATIC:
            external(folder, info, release.WEB / Path(name).name, patched(release.WEB / Path(name).name, name))
    release.atomic(candidate / GPU, patched(previous / GPU, GPU))
    info["files"][GPU] = dict(before=sha(previous / GPU), after=sha(candidate / GPU))
    test = "tests/test_fb_excel_episode.py"
    release.atomic(candidate / test, (SOURCE / test).read_bytes())
    proof = subprocess.run(["runuser", "-u", "fb-auto-post", "--", "/usr/bin/python3", "-B", "-m", "unittest", "tests.test_fb_excel_episode", "-q"],
                           cwd=candidate, capture_output=True, text=True, timeout=90)
    (folder / "tests.txt").write_text(proof.stdout + proof.stderr)
    proof.check_returncode()
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(folder / "ledger-before.sqlite3")) as dst:
        src.backup(dst)
    (folder / "ledger-before.sqlite3").chmod(0o600)
    info["main_api_pid"] = release.run("systemctl", "show", "drama-material-api.service", "-p", "MainPID", "--value")
    release.save(folder / "manifest.json", info)
    print(json.dumps(dict(status="prepared", commit=commit, folder=str(folder))), flush=True)


def activate(folder, rollback=False):
    from scripts import deploy_hit_drama as release, deploy_fb_skipped_recheck as fb
    from scripts.deploy_fb_profile_priority import owner_active
    info = json.loads((folder / "manifest.json").read_text())
    if rollback:
        with closing(sqlite3.connect(release.settings("fb")[2].as_uri() + "?mode=ro", uri=True)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM fb_video_task WHERE length(material_id)=32 AND status IN ('queued','running','submitted','unknown')").fetchone()[0]
        if count:
            raise RuntimeError("unfinished_episode_tasks_keep_compatible_code:" + str(count))
    for path, row in info["static"].items():
        if sha(path) != row["after" if rollback else "before"]:
            raise RuntimeError("external_file_changed:" + path)
    fb.native_active = owner_active
    release.activate("fb", folder, rollback, defer_plan_read=False)
    assert release.run("systemctl", "show", "drama-material-api.service", "-p", "MainPID", "--value") == info["main_api_pid"]


def node_install(folder, unit, rollback=False):
    """Install one reviewed source-host addition; never stop a parent or publisher."""
    commit = source_commit()
    parent = int(subprocess.check_output(["systemctl", "show", unit, "-p", "MainPID", "--value"], text=True))
    runtime = Path(os.readlink("/proc/%s/cwd" % parent))
    target = runtime / GPU
    if rollback:
        info = json.loads((folder / "manifest.json").read_text())
        assert str(runtime) == info["runtime"] and sha(target) == info["after"]
        data = (folder / "prepare_worker.py.old").read_bytes()
    else:
        data = patched(target, GPU)
        compile(data, GPU, "exec")
        folder.mkdir(parents=True, exist_ok=False)
        shutil.copy2(target, folder / "prepare_worker.py.old")
        info = dict(commit=commit, runtime=str(runtime), unit=unit, parent=parent,
                    before=sha(target), after=hashlib.sha256(data).hexdigest())
    temp = target.with_name("prepare_worker.py.episode-next")
    temp.write_bytes(data)
    shutil.copymode(target, temp)
    temp.replace(target)
    info["status"] = "rolled_back_for_new_preparers" if rollback else "installed_for_new_preparers"
    (folder / "manifest.json").write_text(json.dumps(info, indent=2))
    print(json.dumps(info), flush=True)


def recycle(folder, workers):
    info = json.loads((folder / "manifest.json").read_text())
    runtime, unit = Path(info["runtime"]), info["unit"]
    parent = int(subprocess.check_output(["systemctl", "show", unit, "-p", "MainPID", "--value"], text=True))
    assert parent == info["parent"]
    assert "signal.signal(sig, lambda *_: stopping.set())" in (runtime / "features/pipeline_dispatch/worker.py").read_text()
    signaled = []
    for item in json.loads(workers.read_text()):
        assert item["stage"] == "prepare"
        pid = int(item["pid"])
        proc = Path("/proc") / str(pid)
        try:
            if int((proc / "stat").read_text().split()[3]) != parent:
                continue
            assert Path(os.readlink(proc / "cwd")) == runtime and pid > 1 and pid != parent
            os.kill(pid, signal.SIGTERM)
            signaled.append(pid)
        except (ProcessLookupError, FileNotFoundError):
            continue
    print(json.dumps(dict(naturally_draining_prepare_pids=signaled, parent_pid=parent)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "apply", "rollback", "node-install", "node-rollback", "recycle"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--unit")
    parser.add_argument("--workers", type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    assert folder.is_relative_to("/mnt/data-disk") or folder.is_relative_to("/data")
    if args.action == "prepare":
        prepare(folder)
    elif args.action in ("apply", "rollback"):
        activate(folder, args.action == "rollback")
    elif args.action.startswith("node-"):
        node_install(folder, args.unit, args.action == "node-rollback")
    else:
        recycle(folder, args.workers)
