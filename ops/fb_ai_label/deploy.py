"""Install a scoped release. Rollback leaves disclosure history and Meta receipts intact."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

HOME = Path("/mnt/data-disk/fb-ai-label-release-20261211")
DATA = Path("/mnt/data-disk/fb-ai-label")
SOURCE = Path(__file__).resolve().parents[2]
UNIT = "fb-ai-label.service"
SETTINGS = "story-copy-settings.service"
STATE = HOME / "manifest.json"
ASSET = "fb-ai-label.js"
TAG = '<script defer src="/fb-ai-label.js?v=20261211-1"></script>'
OLD_SETTINGS = "cc9c5793e12358ab722bae499f4f77b82ec0ead260496b486557fdf1da770f09"


def run(*args):
    return subprocess.run(args, check=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def replace(path, data):
    temp = path.with_name(path.name + ".fb-ai-label-new")
    temp.write_bytes(data)
    os.chmod(temp, 0o644)
    os.replace(temp, path)


def install():
    mount = subprocess.check_output(["findmnt", "-n", "-o", "UUID", "-T", str(HOME)], text=True).strip()
    if mount != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("unexpected data disk")
    if STATE.exists():
        raise RuntimeError("use existing installation manifest")
    settings = Path("/opt/story-copy/current/features/story_copy").resolve()
    if digest((settings/"settings.py").read_bytes()) != OLD_SETTINGS:
        raise RuntimeError("settings baseline changed")
    copies = {settings / f:(SOURCE / "features/story_copy" / f).read_bytes() for f in ["settings.py", "fb_label_setting.py"]}
    for static in (Path("/usr/share/nginx/html"), Path("/root/drama_material_service/static"),
                   Path("/opt/fb-auto-post/current/static")):
        html = (static / "fb-pages.html").resolve()
        value = html.read_text()
        if value.count("</body>") != 1 or TAG in value:
            raise RuntimeError("Page management template drift")
        copies[html] = value.replace("</body>", TAG + "\n</body>").encode()
        copies[(static / ASSET).resolve()] = (SOURCE / "static" / ASSET).read_bytes()
    Path("/opt/fb-ai-label").mkdir(exist_ok=True)
    ops = SOURCE / "ops/fb_ai_label"
    copies[Path("/opt/fb-ai-label/worker.py")] = (ops/"worker.py").read_bytes()
    copies[Path("/etc/systemd/system") / UNIT] = (ops/UNIT).read_bytes()
    backup = HOME / "before"
    backup.mkdir(exist_ok=False)
    manifest = []
    for ix, (dst, data) in enumerate(copies.items()):
        previous = None
        if dst.exists():
            previous = str(backup / str(ix))
            shutil.copy2(dst, previous)
        manifest.append({"path":str(dst), "previous":previous, "installed":digest(data)})
    STATE.write_text(json.dumps(manifest, indent=2))
    for dst, data in copies.items():
        replace(dst, data)
    DATA.mkdir(mode=0o700, exist_ok=True)
    uid = pwd.getpwnam("fb-auto-post")
    os.chown(DATA, uid.pw_uid, uid.pw_gid)
    run("systemctl", "daemon-reload")
    run("systemctl", "restart", SETTINGS)
    run("systemctl", "is-active", SETTINGS)
    run("runuser", "-u", "fb-auto-post", "--", "/usr/bin/python3", "-B", "/opt/fb-ai-label/worker.py",
        "--init-end", sys.argv[2])
    run("systemctl", "enable", "--now", UNIT)


def rollback():
    manifest = json.loads(STATE.read_text())
    for item in manifest:
        dst = Path(item["path"])
        if dst.exists() and digest(dst.read_bytes()) != item["installed"]:
            raise RuntimeError("later modification: " + str(dst))
    run("systemctl", "disable", "--now", UNIT)
    for item in manifest:
        dst = Path(item["path"])
        if item["previous"]:
            shutil.copy2(item["previous"], dst)
        else:
            dst.unlink(missing_ok=True)
    run("systemctl", "daemon-reload")
    run("systemctl", "restart", SETTINGS)


if __name__ == "__main__":
    if sys.argv[1] == "rollback":
        rollback()
    elif sys.argv[1] == "install" and len(sys.argv) == 3:
        install()
