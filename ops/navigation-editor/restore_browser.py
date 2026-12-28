"""Restore the Chrome page and update the shared sidebar pin on the live shells only."""
import json
import os
import stat
import sys

from deploy import (RELEASE, ROOTS, STATIC, backup, digest, matches, replace, require)


PLAN = RELEASE / "browser-restore.json"
OLD = "92100f741404d5f9d18c628d227ba5d5495deda872f220093639c941826e4126"
BROWSER = "browser-identities.html"
PAUSED = "38261fadae42d2c8bb0fa6935a79f5e0c2afefc6ba5b53f3ebeafc4487a262ad"
PIN = f'src="/quick-nav.js?v={OLD[:12]}"'.encode()


def changes():
    script = (STATIC / "quick-nav.js").read_bytes()
    page = (STATIC / BROWSER).read_bytes()
    new_pin = f'src="/quick-nav.js?v={digest(script)[:12]}"'.encode()
    require(new_pin != PIN and page.count(new_pin) == 1, BROWSER)
    for root in ROOTS:
        target = root / BROWSER
        old = target.read_bytes()
        require(not target.is_symlink() and digest(old) == PAUSED, target)
        yield target, old, page
    for root in ROOTS:
        nav = root / "quick-nav.js"
        old = nav.read_bytes()
        require(not nav.is_symlink() and digest(old) == OLD, nav)
        yield nav, old, script
    for root in ROOTS:
        for path in sorted(root.glob("*.html")):
            original = path.read_bytes()
            if PIN not in original:
                continue
            require(original.count(PIN) == 1, path)
            yield path, original, original.replace(PIN, new_pin)


def snapshot(path, before, after, index):
    info = path.stat()
    row = dict(path=str(path), before=digest(before), after=digest(after),
               uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode),
               backup=f"before/{index}-{path.name}")
    if path.is_symlink():
        # Preserve both original targets. Do not modify a previous release in place.
        row.update(before_link=os.readlink(path), after_link=str(RELEASE / "public" / path.name))
    require(matches(row, "before"), path)
    return row


def verify(rows):
    for row in rows:
        require(matches(row, "after"), row["path"])
        backup(row)
    print("Verified live files and backups:", len(rows))


def rollback(rows):
    conflicts = []
    for row in reversed(rows):
        if matches(row, "before"):
            continue
        if not matches(row, "after"):
            conflicts.append(row["path"])
            continue
        replace(row, "after", "before", backup(row))
    require(not conflicts, conflicts)
    print("Restored original files and symlinks:", len(rows))


def run_plan(mode, plan, changes):
    if mode in ("verify", "rollback"):
        return (verify if mode == "verify" else rollback)(json.loads(plan.read_text()))
    require(mode in ("check", "apply") and not plan.exists(), plan)
    work = list(changes())
    rows = [snapshot(*change, i) for i, change in enumerate(work)]
    print("Planned changes:", len(rows), "linked pages:", sum("before_link" in r for r in rows))
    if mode == "check":
        return
    (RELEASE / "before").mkdir(mode=0o700)
    for row, (_, original, _) in zip(rows, work):
        (RELEASE / row["backup"]).write_bytes(original)
        backup(row)
    with plan.open("x") as out:
        json.dump(rows, out, indent=2)
    installed = []
    try:
        for row, (_, _, new) in zip(rows, work):
            replace(row, "before", "after", new)
            installed.append(row)
        verify(rows)
    except BaseException:
        rollback(installed)
        raise


def main(mode):
    run_plan(mode, PLAN, changes)


if __name__ == "__main__":
    main(sys.argv[1])
