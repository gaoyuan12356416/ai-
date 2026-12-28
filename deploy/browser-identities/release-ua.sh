#!/usr/bin/env bash
# Static assets and the independent browser manager only. Rollback retains the assigned UAs.
set -euo pipefail
umask 077
root=/mnt/data-disk/browser-identities
new=$(cd "$(dirname "$0")/../.." && pwd -P)
rev=${new##*/}
old=$root/releases/a372a535ff8fc1e0542d32c6457ad16069e8178b
backup=$root/backups/$rev
unit=browser-identities.service
dirs=(/root/drama_material_service/static /usr/share/nginx/html)
files=(browser-identities.js browser-identities.html)
[[ "$new" == "$root/releases/$rev" && "$rev" =~ ^[a-f0-9]{40}$ ]]
cd "$new"
sha() { sha256sum "$1" | cut -d' ' -f1; }
check_sessions() {
    # A manager restart drops existing remote control connections.
    test -z "$(ss -Htn state established '( sport = :18995 )')"
    "$root/venv/bin/python" -B - "$root/state/browser.sqlite3" <<'PY'
import sqlite3, sys
db = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
if db.execute("SELECT 1 FROM profiles WHERE desired!='stopped' OR state NOT IN ('stopped','unassigned','error') LIMIT 1").fetchone():
    sys.exit("Browser in use or in transition. Leave the running manager intact.")
PY
}
switch_release() {
    ln -s "$1" "$backup/current.next.$$"
    mv -Tf "$backup/current.next.$$" "$root/current"
}
copy_asset() {
    install -m 644 "$1" "$2.new.$$"
    mv -Tf "$2.new.$$" "$2"
}
start_manager() {
    systemctl start "$unit"
    for _ in {1..30}; do
        if [[ "$(curl --noproxy '*' -s --max-time 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:18995/api/browser/session || true)" == 401 ]]; then
            systemctl is-active --quiet "$unit"
            return
        fi
        sleep .25
    done
    return 1
}
restore() {
    local current
    current=$(readlink -f "$root/current")
    [[ "$current" == "$new" || "$current" == "$old" ]]
    for i in 0 1; do
        for f in "${files[@]}"; do
            cmp -s "${dirs[i]}/$f" "$backup/$i-$f" || cmp -s "${dirs[i]}/$f" "static/$f"
        done
    done
    if [[ "$current" == "$new" ]]; then
        check_sessions
        systemctl stop "$unit"
        switch_release "$old"
    fi
    start_manager
    for i in 0 1; do
        for f in "${files[@]}"; do copy_asset "$backup/$i-$f" "${dirs[i]}/$f"; done
    done
    echo "Restored manager and pages. Kept profile data, assignments and audit."
}
if [[ "${1:-}" == rollback ]]; then
    (cd "$backup" && sha256sum -c static.sha256)
    restore
    exit 0
fi
[[ "${1:-}" == apply && "$(readlink -f "$root/current")" == "$old" ]]
systemctl is-active --quiet "$unit"
test "$(sha static/browser-identities.js | cut -c1-12)" = "$(sed -nE 's#.*browser-identities.js\?v=([a-f0-9]+)".*#\1#p' static/browser-identities.html)"
for d in "${dirs[@]}"; do
    test "$(sha "$d/browser-identities.js")" = 9c6e5697a159845a86f115945ae22519735304e88bd0bcf955a52c229e687e25
    test "$(sha "$d/browser-identities.html")" = 192e388b4c4b800f75317ee4c20fdf081529f3cfeb22a09a057c11e5f083bd8a
done
check_sessions
mkdir -m 700 "$backup"
printf '%s\n' "$old" > "$backup/prior-release"
for i in 0 1; do
    for f in "${files[@]}"; do cp -p "${dirs[i]}/$f" "$backup/$i-$f"; done
done
(cd "$backup" && sha256sum [01]-browser-identities.* > static.sha256)
"$root/venv/bin/python" -B - "$root/state" "$backup" <<'PY'
from pathlib import Path
import sqlite3, sys
for name in ("browser.sqlite3", "profiles/pool.sqlite3"):
    src = sqlite3.connect("file:" + str(Path(sys.argv[1], name)) + "?mode=ro", uri=True)
    dst = sqlite3.connect(Path(sys.argv[2], Path(name).name))
    src.backup(dst)
    assert dst.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    src.close()
    dst.close()
PY
check_sessions
trap 'trap - ERR; restore; exit 1' ERR
systemctl stop "$unit"
check_sessions
"$root/venv/bin/python" -B - "$root/state" <<'PY'
from features.browser_identities.store import Store
import sys
print("Assigned fixed UAs:", Store(sys.argv[1]).assign_missing_uas())
PY
switch_release "$new"
start_manager
for i in 0 1; do
    for f in "${files[@]}"; do
        cmp -s "${dirs[i]}/$f" "$backup/$i-$f"
        copy_asset "static/$f" "${dirs[i]}/$f"
        cmp -s "${dirs[i]}/$f" "static/$f"
    done
done
trap - ERR
echo "Activated $rev. Backup: $backup"
