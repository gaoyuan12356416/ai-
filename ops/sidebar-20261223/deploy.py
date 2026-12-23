"""Install only the shared sidebar, its immutable references and two shell route fixes."""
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
OLD = "50f56d9356fff83e6a6c9c0689fe12cd1d64d58e88a3edaba8e6d46feb4b5fc2"
PIN = b'src="/quick-nav.js?v=' + OLD[:12].encode() + b'"'
ROUTE = b'if (url.origin !== window.location.origin) return "";'
FIX = ROUTE.replace(b'origin)', b'origin || url.pathname === "/clip-batches.html")')
SHELLS = ("index.html", "drama-synthesis.html")
LINK = "x-tag-auto-publish-runs.html"
ARCHIVED = {
    "tt-account-settings", "tt-auto-publish-runs", "tt-auto-publish-template",
    "tt-auto-publish-templates", "tt-post-pool", "tt-publish-logs", "x-auto-publish-runs",
    "x-auto-publish-template", "x-auto-publish-templates", "x-post-material-pool",
}


def digest(data):
    return sha256(data).hexdigest()


def require(condition, path):
    if not condition:
        raise RuntimeError("Unexpected contents or concurrent change: " + str(path))


def update_page(page, data, version):
    # Never install the checkout's full HTML over independently deployed pages.
    if page.name in SHELLS:
        require(data.count(ROUTE) == 1 and (SOURCE / page.name).read_bytes().count(FIX) == 1, page)
        data = data.replace(ROUTE, FIX)
    return data.replace(PIN, b'src="/quick-nav.js?v=' + version.encode() + b'"')


def changes():
    script = (SOURCE / "quick-nav.js").read_bytes()
    version = digest(script)[:12]
    for root in ROOTS:
        page = root / "quick-nav.js"
        original = page.read_bytes()
        require(not page.is_symlink() and digest(original) == OLD, page)
        yield page, original, script
    for root in ROOTS:
        for page in sorted(root.glob("*.html")):
            if page.stem in ARCHIVED or page.name.startswith(("ad-control", "ad-material")):
                continue
            original = page.read_bytes()
            if page.name not in SHELLS and PIN not in original:
                continue
            require(original.count(PIN) == 1, page)
            if page.is_symlink():
                require(page.name == LINK and page.resolve().parent == BASE.parent / "navigation-20261222", page)
            yield page, original, update_page(page, original, version)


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
            row.update(before_link=os.readlink(path), after_link=str(BASE.parent / "navigation-20261223" / LINK))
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
