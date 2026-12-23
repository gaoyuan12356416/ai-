"""Install the independent sidebar editor from a GitHub release and undo this release only."""
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time


CODE = Path(__file__).resolve().parent
STATIC = CODE.parents[1] / "static"
RELEASE = STATIC.parent.parent
PLAN = RELEASE / "navigation-changes.json"
ROOTS = (Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html"))
DATA = Path("/mnt/data-disk/navigation-editor/data")
ACCOUNT = "ai-nav-layout"
UNIT = Path("/etc/systemd/system/navigation-editor.service")
PROXY = Path("/etc/nginx/default.d/navigation-editor.conf")
ROUTES = PROXY.with_name("drama-material-api.conf")
EDITOR = ("navigation-editor.css", "navigation-editor.js", "navigation.html")
LINK = "x-tag-auto-publish-runs.html"
OLD_TARGET = Path("/mnt/data-disk/ai-ops-20261214/navigation-20261223-cards") / LINK
OLD = "ff8b10656940e0a5836feefe6fd327cb3f69b04af16534e5104b23e9650b8108"
PIN = b'src="/quick-nav.js?v=' + OLD[:12].encode() + b'"'
TEMPLATE = "x-tag-auto-publish-templates.html"
OLD_TEMPLATE = Path("/mnt/data-disk/x-execution-review-20261208/releases") / (
    "af36958d3abf2252d39bc2186bc2549276b3ee57/outcome/static/" + TEMPLATE)
# Several active channel pages still reference older cached copies. Leave retired
# 410 pages alone. Only change the shared script tag on each live shell.
PINS = (PIN,) + tuple(b'src="/quick-nav.js?v=' + tag + b'"' for tag in (
    b"50f56d9356ff", b"1221cw", b"1223fbad", b"20261218-clip", b"vivid3620a", b"20261126-material-channels"))
SHELL = b'const STANDALONE_VIEW_PATHS = {'


def digest(data):
    return sha256(data).hexdigest() if data is not None else None


def require(ok, target):
    if not ok:
        raise RuntimeError("Unexpected state or concurrent edit: " + str(target))


def run(*args):
    subprocess.run(args, check=True)


def change_set():
    code = (CODE / "layout_server.py").read_bytes()
    compile(code, "layout_server.py", "exec")
    service = (CODE / UNIT.name).read_bytes()
    require(service.count(b"@CODE@") == 1, UNIT)
    yield UNIT, None, service.replace(b"@CODE@", os.fsencode(CODE))
    for root in ROOTS:
        for name in EDITOR:
            yield root / name, None, (STATIC / name).read_bytes()
    yield PROXY, None, (CODE / PROXY.name).read_bytes()
    config = ROUTES.read_bytes()
    blocks = re.findall(rb"(?m)^location = /navigation\.html \{[^{}]*\}", config)
    old = b"try_files /index.html =404;"
    require(len(blocks) == 1 and blocks[0].count(old) == 1, ROUTES)
    yield ROUTES, config, config.replace(blocks[0], blocks[0].replace(old, b"try_files /navigation.html =404;"))

    script = (STATIC / "quick-nav.js").read_bytes()
    html = (STATIC / "navigation.html").read_bytes()
    for asset in ("quick-nav.js", "navigation-editor.js", "navigation-editor.css"):
        version = digest((STATIC / asset).read_bytes())[:12]
        require(f'/{asset}?v={version}"'.encode() in html, asset)
    require(script and digest(script) != OLD, STATIC / "quick-nav.js")
    replacement = b'src="/quick-nav.js?v=' + digest(script)[:12].encode() + b'"'
    for root in ROOTS:
        target = root / "quick-nav.js"
        previous = target.read_bytes()
        require(digest(previous) == OLD, target)
        yield target, previous, script
    for root in ROOTS:
        updated = set()
        for page in sorted(root.glob("*.html")):
            original = page.read_bytes()
            pins = [pin for pin in PINS if pin in original]
            if not pins:
                continue
            require(len(pins) == 1 and original.count(pins[0]) == 1, page)
            content = original.replace(pins[0], replacement)
            if page.name in ("index.html", "drama-synthesis.html"):
                require(content.count(SHELL) == 1 and b'navigation: "/navigation.html"' not in content, page)
                content = content.replace(SHELL, SHELL + b'\n      navigation: "/navigation.html",')
            updated.add(page.name)
            yield page, original, content
        require({"index.html", "drama-synthesis.html", LINK} <= updated, root)
        print("Pinned pages", root, len(updated))


def matches(row, stage):
    path = Path(row["path"])
    if row[stage] is None:
        return not os.path.lexists(path)
    link = os.readlink(path) if path.is_symlink() else None
    return (link == row.get(stage + "_link") and path.is_file()
            and digest(path.read_bytes()) == row[stage])


def describe(path, before, after):
    require(after, path)
    row = dict(path=str(path), before=digest(before), after=digest(after), mode=0o644, uid=0, gid=0)
    if before is not None:
        info = path.stat()
        row.update(mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid)
        if path.name in (LINK, TEMPLATE):
            original = OLD_TARGET if path.name == LINK else OLD_TEMPLATE
            row.update(before_link=str(original), after_link=str(RELEASE / "public" / path.name))
    require(matches(row, "before"), path)
    return row


def replace(row, src, dst, data):
    path = Path(row["path"])
    require(digest(data) == row[dst], path)
    if data is None:  # This release created the file.
        require(matches(row, src), path)
        path.unlink()
    else:
        with tempfile.TemporaryDirectory(dir=str(path.parent), prefix=".nav-") as tmp:
            staged = Path(tmp) / path.name
            target = row.get(dst + "_link")
            if target:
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


def account():
    import pwd
    try:
        user = pwd.getpwnam(ACCOUNT)
    except KeyError:
        run("useradd", "--system", "--user-group", "--no-create-home", "--home-dir",
            "/nonexistent", "--shell", "/usr/sbin/nologin", ACCOUNT)
        user = pwd.getpwnam(ACCOUNT)
    require(user.pw_uid > 0 and user.pw_gid > 0 and user.pw_shell.endswith("/nologin"), ACCOUNT)
    if not DATA.exists():
        DATA.mkdir(mode=0o700)
        os.chown(DATA, user.pw_uid, user.pw_gid)
    require(not DATA.is_symlink() and DATA.stat().st_uid == user.pw_uid and
            stat.S_IMODE(DATA.stat().st_mode) == 0o700, DATA)
    run("runuser", "-u", ACCOUNT, "--", "test", "-r", str(CODE / "layout_server.py"))


def probe(port, path, status, expected=None):
    # Use only loopback. No login cookies, account actions or writes.
    for _ in range(30):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", path, headers={"Host": "ai.yingliangads.com"})
            response = conn.getresponse()
            body = response.read()
            if (response.status == status and
                    (digest(body) == expected if expected else "no-store" in response.getheader("Cache-Control", ""))):
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(.25)
    raise RuntimeError(f"Local verification failed on port {port} for {path}")


def reload_proxy():
    run("nginx", "-t")
    run("systemctl", "reload", "nginx")


def backup(row):
    if row["before"] is None:
        return None
    data = (RELEASE / row["backup"]).read_bytes()
    require(digest(data) == row["before"], row["backup"])
    return data


def rollback(installed=None):
    # Refuse to replace a newer page or configuration. Bind the service stop to
    # this release's exact unit. The persistent data and account survive rollback.
    rows = json.loads(PLAN.read_text()) if installed is None else installed
    changed = []
    for row in reversed(rows):
        if matches(row, "before"):
            continue
        require(matches(row, "after"), row["path"])
        changed.append((row, backup(row)))
    for row, data in changed:
        path = Path(row["path"])
        if path == UNIT:
            require(matches(row, "after"), path)
            run("systemctl", "disable", "--now", UNIT.name)
        replace(row, "after", "before", data)
        if path == PROXY:
            reload_proxy()
        if path == UNIT:
            run("systemctl", "daemon-reload")
    print("Restored", len(changed), "files. Retained", DATA)


def verify():
    rows = json.loads(PLAN.read_text())
    for row in rows:
        require(matches(row, "after"), row["path"])
        backup(row)
    run("systemctl", "is-active", UNIT.name, "nginx")
    run("systemctl", "is-enabled", UNIT.name)
    probe(19087, "/api/ui/navigation-layout", 401)
    for scope in ("ui", "admin"):
        probe(80, "/api/" + scope + "/navigation-layout", 401)
    for name in (*EDITOR, "quick-nav.js", LINK, TEMPLATE, "tt-account-settings.html", "x-auto-publish-runs.html"):
        probe(80, "/" + name, 200, digest((ROOTS[-1] / name).read_bytes()))
    print("Verified installed files and backups", len(rows))


def install(apply):
    require(not PLAN.exists(), PLAN)
    work = [(describe(path, before, after), before, after) for path, before, after in change_set()]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 19087))
    state = subprocess.check_output(["systemctl", "show", UNIT.name, "-p", "LoadState", "--value"])
    require(state.strip() == b"not-found", UNIT)
    print("Files", len(work), "script version", digest((STATIC / "quick-nav.js").read_bytes())[:12])
    if not apply:
        return
    (RELEASE / "before").mkdir(mode=0o700)
    for i, (row, before, _) in enumerate(work):
        if before is not None:
            row["backup"] = "before/" + str(i) + "-" + Path(row["path"]).name
            (RELEASE / row["backup"]).write_bytes(before)
            backup(row)
    with PLAN.open("x") as out:
        json.dump([row for row, _, _ in work], out, indent=2)
    account()
    installed = []
    try:
        for row, _, after in work:
            replace(row, "before", "after", after)
            installed.append(row)
            path = Path(row["path"])
            if path == UNIT:
                run("systemctl", "daemon-reload")
                run("systemctl", "enable", "--now", UNIT.name)
                probe(19087, "/api/ui/navigation-layout", 401)
            if path == ROUTES:
                reload_proxy()
                probe(80, "/api/ui/navigation-layout", 401)
                probe(80, "/navigation.html", 200, digest((STATIC / "navigation.html").read_bytes()))
        verify()
    except BaseException:
        # A page edited after preflight belongs to the other release. Undo only
        # completed writes from this attempt, leaving that page untouched.
        rollback(installed)
        raise


if __name__ == "__main__":
    mode, = sys.argv[1:]
    if mode in ("check", "apply"):
        install(mode == "apply")
    elif mode == "verify":
        verify()
    elif mode == "rollback":
        rollback()
    else:
        raise ValueError(mode)
