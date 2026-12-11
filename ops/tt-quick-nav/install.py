"""Install shared sidebar assets and update cache keys on mutable HTML entry points."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


SOURCE = Path(__file__).resolve().parents[2]
ROOTS = (Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html"))
ASSETS = ("ui-topbar.css", "quick-nav.js")
BASE = "4246690d94736f8d0b993324e125233d4a271556"
TAG = re.compile(rb"""(<(?:script\b[^<>]*?\bsrc|link\b[^<>]*?\bhref)=["'])/(quick-nav\.js|ui-topbar\.css)(?:\?[^"']*)?(?=["'])""", re.I)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        info = path.stat()
        shutil.copymode(path, tmp)
        os.chown(tmp, info.st_uid, info.st_gid)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def plan(folder):
    folder.mkdir(mode=0o700)
    entries = []
    versions = {}
    def record(path, old, new):
        if new == old:
            return
        index = str(len(entries))
        (folder / (index + ".before")).write_bytes(old)
        (folder / (index + ".after")).write_bytes(new)
        entries.append({"path": str(path), "before": digest(old), "after": digest(new)})

    for name in ASSETS:
        new = (SOURCE / "static" / name).read_bytes()
        base = subprocess.check_output(["git", "-C", str(SOURCE), "show", BASE + ":static/" + name])
        versions[name.encode()] = digest(new)[:12].encode()
        for root in ROOTS:
            path = root / name
            old = path.read_bytes()
            if old not in (new, base):
                raise ValueError("Shared asset changed since baseline: " + str(path))
            record(path, old, new)

    for root in ROOTS:
        for path in sorted(root.glob("*.html")):
            old = path.read_bytes()
            tags = TAG.findall(old)
            if not any(name == b"quick-nav.js" for _, name in tags):
                continue
            if path.is_symlink():
                # Independently versioned pages use the short-lived shared stylesheet.
                if b'/ui-topbar.css"' not in old:
                    raise ValueError("Check shared stylesheet on linked page: " + str(path))
                continue
            new = TAG.sub(lambda m: m[1] + b"/" + m[2] + b"?v=" + versions[m[2]], old)
            record(path, old, new)
    (folder / "manifest.json").write_text(json.dumps(entries, indent=2) + "\n")
    return entries


def switch(folder, action):
    entries = json.loads((folder / "manifest.json").read_text())
    src, dst = ("before", "after") if action == "apply" else ("after", "before")
    changes = []
    for i, entry in enumerate(entries):
        path = Path(entry["path"])
        old, new = [(folder / (str(i) + "." + side)).read_bytes() for side in (src, dst)]
        if digest(old) != entry[src] or digest(new) != entry[dst]:
            raise ValueError("Backup checksum mismatch for " + str(path))
        live = path.read_bytes()
        if live == new:
            continue
        if live != old and path.suffix == ".html":
            # Roll back only our tag changes if another feature edited the same page.
            old_tags, new_tags = [list(TAG.finditer(data)) for data in (old, new)]
            if [m[2] for m in old_tags] != [m[2] for m in new_tags] or len({m[2] for m in old_tags}) != len(old_tags):
                raise ValueError("Ambiguous asset links in " + str(path))
            replacements = {a[0]: b[0] for a, b in zip(old_tags, new_tags)}
            if set(m[0] for m in TAG.finditer(live)) != set(replacements):
                raise ValueError("Concurrent asset version change: " + str(path))
            new = TAG.sub(lambda m: replacements[m[0]], live)
        elif live != old:
            raise ValueError("Concurrent asset edit: " + str(path))
        changes.append((path, live, new))
    if action != "check-rollback":
        for path, live, new in changes:
            if path.read_bytes() != live or path.is_symlink():
                raise ValueError("Changed while switching: " + str(path))
            atomic(path, new)
    print(action, len(changes), "files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "apply", "check-rollback", "rollback"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        print("Prepared", len(plan(args.folder)), "files")
    else:
        switch(args.folder, args.action)
