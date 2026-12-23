"""Restore the original sidebar cards and delegate selection to shared navigation."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[2] / "static"
BASE = SOURCE.parent.parent
PLAN = BASE / "sidebar-changes.json"
ROOTS = [Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html")]
OLD = "2269ee997c72e3b535d492942008d02d12e05de333314e3e1987af7e5182a8fb"
PIN = b'src="/quick-nav.js?v=' + OLD[:12].encode() + b'"'
# The live shells contain independent releases. Apply only the navigation diff.
SHELL_EDITS = (
    (b'window.QuickNav?.setActive?.(els.quickNav, activeKey);',
     b'if (window.QuickNav?.setActive) return window.QuickNav.setActive(els.quickNav, activeKey);'),
    (b'navButton?.closest(".nav-group")?.classList.remove("collapsed");',
     b'if (!window.QuickNav?.setActive) navButton?.closest(".nav-group")?.classList.remove("collapsed");'),
    (b'els.quickNav.dataset.rendered = "1";\n      markQuickNavActive(activeKey);',
     b'els.quickNav.dataset.rendered = "1";'),
)
LINK = "x-tag-auto-publish-runs.html"


def digest(data):
    return sha256(data).hexdigest()


def require(condition, path):
    if not condition:
        raise RuntimeError("Unexpected contents or concurrent change: " + str(path))


def changes():
    script = (SOURCE / "quick-nav.js").read_bytes()
    version = digest(script)[:12]
    for root in ROOTS:
        page = root / "quick-nav.js"
        original = page.read_bytes()
        require(not page.is_symlink() and digest(original) == OLD, page)
        yield page, original, script
    replacement = b'src="/quick-nav.js?v=' + version.encode() + b'"'
    for root in ROOTS:
        for page in sorted(root.glob("*.html")):
            original = page.read_bytes()
            if PIN not in original:
                continue
            require(original.count(PIN) == 1, page)
            if page.is_symlink():
                require(page.name == LINK and page.resolve().parent == BASE.parent / "navigation-20261223-channels", page)
            updated = original.replace(PIN, replacement)
            if page.name in ("index.html", "drama-synthesis.html"):
                for old, new in SHELL_EDITS:
                    require(updated.count(old) == 1, page)
                    updated = updated.replace(old, new)
            yield page, original, updated


def matches(row, stage):
    page = Path(row["path"])
    link = os.readlink(page) if page.is_symlink() else None
    return (link == row.get(stage + "_link") and page.is_file()
            and digest(page.read_bytes()) == row[stage])


def replace(row, src, dst, data):
    path = Path(row["path"])
    require(digest(data) == row[dst], path)
    target = row.get(dst + "_link")
    with tempfile.TemporaryDirectory(dir=str(path.parent), prefix=".sidebar-") as tmp:
        staged = Path(tmp) / path.name
        if target:
            # Keep both generations of the X release intact.
            pin = Path(target)
            if dst == "after" and not pin.exists():
                pin.parent.mkdir(mode=0o755, exist_ok=True)
                with pin.open("xb") as out:
                    out.write(data)
                pin.chmod(row["mode"])
            require(digest(pin.read_bytes()) == row[dst], pin)
            staged.symlink_to(pin)
        else:
            staged.write_bytes(data)
            staged.chmod(row["mode"])
            os.chown(staged, row["uid"], row["gid"])
        require(matches(row, src), path)
        os.replace(staged, path)
    require(matches(row, dst), path)


def rollback():
    rows = json.loads(PLAN.read_text())
    conflicts = []
    for row in reversed(rows):
        if not matches(row, 'before') and not matches(row, 'after'):
            conflicts.append(row['path'])
            continue
        if not matches(row, "before"):
            replace(row, "after", "before", (BASE / row["backup"]).read_bytes())
    require(not conflicts, conflicts)
    print("restored", len(rows))


def main(mode):
    if mode == "rollback":
        return rollback()
    if mode == "verify":
        rows = json.loads(PLAN.read_text())
        for row in rows:
            require(matches(row, "after"), row["path"])
            require(digest((BASE / row["backup"]).read_bytes()) == row["before"], row["backup"])
        print("verified active files and backups", len(rows))
        return
    if mode not in ("apply", "check"):
        raise ValueError(mode)
    work = list(changes())
    print("files", len(work), "script version", digest(work[0][2])[:12])
    if mode == "check":
        return
    rows = []
    (BASE / "before").mkdir(mode=0o700)
    for i, (path, before, after) in enumerate(work):
        backup = Path("before") / (str(i) + "-" + path.name)
        info = path.stat()
        row = dict(path=str(path), backup=str(backup), mode=stat.S_IMODE(info.st_mode),
                   uid=info.st_uid, gid=info.st_gid, before=digest(before), after=digest(after))
        if path.is_symlink():
            row.update(before_link=os.readlink(path), after_link=str(BASE.parent / "navigation-20261223-cards" / LINK))
        (BASE / backup).write_bytes(before)
        require(digest((BASE / backup).read_bytes()) == row["before"] and matches(row, "before"), path)
        rows.append(row)
    with PLAN.open("x") as out:
        json.dump(rows, out, indent=2)
    try:
        for row, (_, _, after) in zip(rows, work):
            replace(row, "before", "after", after)
    except Exception:
        rollback()
        raise
    main("verify")


if __name__ == "__main__":
    main(sys.argv[1])
