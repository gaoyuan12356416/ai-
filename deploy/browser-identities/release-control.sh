#!/usr/bin/env bash
# Install from releases/<git sha>. No database writes or desktop recreation.
set -Eeuo pipefail
umask 077
root=/mnt/data-disk/browser-identities
new=$(cd "$(dirname "$0")/../.." && pwd -P)
rev=$(basename "$new")
[[ "$rev" =~ ^[0-9a-f]{40}$ && "$new" == "$root/releases/$rev" ]]
backup=$root/backups/$rev
old=$(readlink -f "$root/current")
if [[ "${1:-}" == rollback ]]; then old=$(cat "$backup/prior-release"); fi
[[ "$old" =~ ^$root/releases/[0-9a-f]{40}$ && "$old" != "$new" ]]
unit=browser-identities.service
dirs=(/root/drama_material_service/static /usr/share/nginx/html)
js=browser-identities.js
html=browser-identities.html
cd "$new"

idle() {
    # Only this manager's sockets and desktop transitions are affected.
    test -z "$(ss -Htn state established '( sport = :18995 or sport = :19781 )')" || return 1
    "$root/venv/bin/python" -B - "$root/state/browser.sqlite3" <<'PY'
import sqlite3, sys
db = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
if db.execute("SELECT 1 FROM profiles WHERE state NOT IN ('unassigned','stopped','error','running') OR pending IS NOT NULL OR (desired='running')!=(state='running') LIMIT 1").fetchone():
    sys.exit("Browser currently active or in transition. Preserve the existing manager.")
PY
}
activate() {
    idle
    systemctl stop "$unit"
    if ! idle; then systemctl start "$unit"; return 1; fi
    ln -s "$1" "$backup/current.next.$$"
    mv -Tf "$backup/current.next.$$" "$root/current"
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
publish() {
    local i f dst source
    for i in 0 1; do
        for f in "$js" "$html"; do
            dst=${dirs[i]}/$f
            source=$backup/$1-$i-$f
            if cmp -s "$dst" "$source"; then continue; fi
            cmp -s "$dst" "$backup/$2-$i-$f"
            install -m 644 "$source" "$dst.new.$$"
            mv -Tf "$dst.new.$$" "$dst"
            cmp "$dst" "$source"
        done
    done
}
restore() {
    (cd "$backup" && sha256sum -c manifest.sha256)
    local current
    current=$(readlink -f "$root/current")
    [[ "$current" == "$new" || "$current" == "$old" ]]
    if [[ "$current" == "$new" ]]; then activate "$old"; else systemctl start "$unit"; fi
    publish before after
    echo "Restored code and viewer, preserved current profile data and receipts."
}
if [[ "${1:-}" == rollback ]]; then restore; exit 0; fi
[[ "${1:-}" == apply && "$old" == "$root/releases/${2:?expected currently active commit}" ]]
systemctl is-active --quiet "$unit"
idle
mkdir -m 700 "$backup"
printf '%s\n' "$old" > "$backup/prior-release"
for i in 0 1; do
    d=${dirs[i]}
    cmp "$old/static/$js" "$d/$js"
    cp -p "$d/$html" "$backup/before-$i-$html"
    cp -p "$d/$js" "$backup/before-$i-$js"
    cp "static/$js" "$backup/after-$i-$js"
    # Retain the current navigation bundle and all unrelated page edits.
    "$root/venv/bin/python" -B - "$backup/before-$i-$html" "$backup/after-$i-$html" "$old/static/$js" "static/$js" <<'PY'
import hashlib, sys
from pathlib import Path
before, after, previous, script = map(Path, sys.argv[1:])
def ref(path):
    return b'/browser-identities.js?v=' + hashlib.sha256(path.read_bytes()).hexdigest()[:12].encode()
source = before.read_bytes()
if source.count(ref(previous)) != 1 or ref(script) not in script.with_suffix('.html').read_bytes():
    sys.exit("Viewer version mismatch")
source = source.replace(ref(previous), ref(script))
old_title = "管理远端 Chrome、代理和新 IP 申请".encode()
new_title = "管理远端浏览器、代理和新 IP 申请".encode()
after.write_bytes(source.replace(old_title, new_title))
PY
done
(cd "$backup" && sha256sum before-* after-* > manifest.sha256)
trap 'trap - ERR; restore; exit 1' ERR
activate "$new"
publish after before
trap - ERR
echo "Activated $rev. Backup: $backup"
