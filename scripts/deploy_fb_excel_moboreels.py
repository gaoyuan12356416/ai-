"""Scoped GitHub-first Excel product/template update; keep publishing ledgers."""
import argparse
from contextlib import closing
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_hit_drama as release
from scripts.deploy_fb_excel_episode import external
from scripts.deploy_pipeline_runtime import preserve_tree_owners, verify_source

BASE = "9517fc80a3a958e8a805ad91f71d70eb0ef31295"
TEMPLATE = "static/fb-excel-template.xlsx"
TEMPLATE_BASE = "162ab588e01af538403b6fc17a101dbcd80fdb1b6c2242f91242839c60c67bbf"
FILES = ["features/fb_video_publish/excel.py", TEMPLATE] + ["static/" + name for name in (
    "fb-excel-publish.js", "fb-video-publish.js", "fb-pages.html",
    "fb-video-publish.html", "fb-video-publish-records.html")]
TESTS = ("tests.test_fb_excel_moboreels", "tests.test_fb_excel_episode")


def patched(path, relative):
    if relative == TEMPLATE:
        assert release.sha(path) == TEMPLATE_BASE, "template_changed:" + str(path)
        return (SOURCE / relative).read_bytes()
    if relative.endswith(".html"):
        # Runtime HTML copies retain their own later navigation/feature scripts.
        content, count = re.subn(r'(/fb-video-publish\.js)(?:\?[^"\']*)?',
                                r'\1?v=20261203-moboreels-v1', path.read_text())
        assert count == 1, "component_loader_missing:" + str(path)
        return content.encode()
    before = subprocess.check_output(["git", "-C", str(SOURCE), "show", BASE + ":" + relative]).decode()
    after = (SOURCE / relative).read_text()
    current = path.read_text()
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    for group in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_grouped_opcodes(2):
        old = "".join(a[group[0][1]:group[-1][2]])
        new = "".join(b[group[0][3]:group[-1][4]])
        assert old and current.count(old) == 1, "patch_context_changed:" + str(path)
        current = current.replace(old, new, 1)
    return current.encode()


def prepare(folder):
    commit = verify_source(SOURCE, "HEAD")
    assert release.run("findmnt", "-rn", "-o", "UUID", "--mountpoint", "/mnt/data-disk") == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8"
    current, _, db = release.settings("fb")
    previous, candidate = current.resolve(), folder / "candidate"
    size = sum(p.stat().st_size for p in previous.rglob("*") if p.is_file() and not p.is_symlink())
    assert shutil.disk_usage("/mnt/data-disk").free > size + db.stat().st_size + 256 * 1024 * 1024
    folder.mkdir(parents=True, exist_ok=False)
    folder.chmod(0o755)
    shutil.copytree(previous, candidate, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
    preserve_tree_owners(previous, candidate)
    info = dict(platform="fb", commit=commit, source=str(SOURCE), previous=str(previous), candidate=str(candidate),
                files={}, static={}, status="prepared")
    for relative in FILES:
        data = patched(previous / relative, relative)
        if relative.endswith(".py"):
            compile(data, relative, "exec")
        release.atomic(candidate / relative, data)
        info["files"][relative] = dict(before=release.sha(previous / relative), after=release.sha(candidate / relative))
        main = Path("/root/drama_material_service") / relative
        external(folder, info, main, patched(main, relative))
        if relative.startswith("static/"):
            web = release.WEB / Path(relative).name
            external(folder, info, web, patched(web, relative))
    for module in TESTS:
        relative = module.replace(".", "/") + ".py"
        release.atomic(candidate / relative, (SOURCE / relative).read_bytes())
    proof = subprocess.run(["runuser", "-u", "fb-auto-post", "--", "/usr/bin/python3", "-B", "-m", "unittest", *TESTS, "-q"],
                           cwd=candidate, capture_output=True, text=True, timeout=90)
    (folder / "tests.txt").write_text(proof.stdout + proof.stderr)
    assert proof.returncode == 0, "candidate_tests_failed:" + proof.stderr[-2000:]
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(folder / "ledger-before.sqlite3")) as dst:
        src.backup(dst)
    (folder / "ledger-before.sqlite3").chmod(0o600)
    info["main_api_pid"] = release.run("systemctl", "show", "drama-material-api.service", "-p", "MainPID", "--value")
    release.save(folder / "manifest.json", info)
    print(json.dumps(dict(status="prepared", commit=commit, folder=str(folder))), flush=True)


def activate(folder, rollback=False):
    info = json.loads((folder / "manifest.json").read_text())
    for path, row in info["static"].items():
        assert release.sha(path) == row["after" if rollback else "before"], "external_file_changed:" + path
    # Previously supported frozen Moboreels tasks use the same schema and worker.
    # A parser rollback therefore retains execution and all current business facts.
    from scripts import deploy_fb_skipped_recheck as fb
    from scripts.deploy_fb_profile_priority import owner_active
    original = fb.native_active
    try:
        fb.native_active = owner_active
        release.activate("fb", folder, rollback, defer_plan_read=False)
    finally:
        fb.native_active = original
    assert release.run("systemctl", "show", "drama-material-api.service", "-p", "MainPID", "--value") == info["main_api_pid"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "apply", "rollback"))
    parser.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args()
    folder = args.folder.resolve()
    assert folder.is_relative_to("/mnt/data-disk")
    if args.action == "prepare":
        prepare(folder)
    else:
        activate(folder, args.action == "rollback")
