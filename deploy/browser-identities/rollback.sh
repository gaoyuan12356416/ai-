#!/usr/bin/env bash
# Run the copy in backups/<revision> after stopping affected desktops normally.
set -euo pipefail
umask 077
backup=$(cd "$(dirname "$0")" && pwd -P)
revision=$(cat "$backup/revision")
root=/mnt/data-disk/browser-identities
app=/root/drama_material_service
web=/usr/share/nginx/html
test "$(findmnt -no UUID /mnt/data-disk)" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
test "$(readlink -f "$root/current")" = "$root/releases/$revision"
sha256sum --check --quiet "$backup/installed.sha256"
check_stopped() {
    "$root/venv/bin/python" - "$root/state/browser.sqlite3" <<'PY'
import sqlite3,sys
with sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True) as db:
    busy=db.execute("SELECT count(*) FROM profiles WHERE desired='running' OR state NOT IN ('unassigned','stopped','error')").fetchone()[0]
    if busy:
        sys.exit("Stop the affected browser profiles and confirm their state before rollback")
PY
}
check_stopped
systemctl stop browser-identities.service
if ! check_stopped; then
    systemctl start browser-identities.service
    exit 1
fi
systemctl disable browser-identities.service
restore() {
    local tmp
    tmp=$(mktemp "$2.browser.XXXXXXXX")
    cp -p "$1" "$tmp"
    mv -f "$tmp" "$2"
}
restore "$backup/app.py" "$app/app.py"
restore "$backup/app-nav.js" "$app/static/quick-nav.js"
restore "$backup/web-nav.js" "$web/quick-nav.js"
bash "$backup/switch-api.sh" "$backup/rollback-switch"
# Retain all state, keys, deployment artifacts, and any untracked files.
while read -r digest file; do
    case "$file" in
        "$app/app.py"|"$app/static/quick-nav.js"|"$web/quick-nav.js") continue ;;
    esac
    test "$(sha256sum "$file" | cut -d' ' -f1)" = "$digest"
    mkdir -p "$backup/retired$(dirname "$file")"
    mv "$file" "$backup/retired$file"
done < "$backup/installed.sha256"
mv "$root/current" "$backup/current"
systemctl daemon-reload
nginx -t
systemctl reload nginx
echo "Rolled back $revision, retained browser state"
