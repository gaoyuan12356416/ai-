#!/usr/bin/env bash
# Apply manager, then worker, with the same staged route map on each.
# To revert, use rollback for the worker, then the manager. Never copy a DB back.
set -Eeuo pipefail
umask 077
release=$(cd "$(dirname "$0")/../../.." && pwd -P)
rev=$(basename "$release")
case "$1" in
    manager)
        root=/mnt/data-disk/browser-identities
        unit=browser-identities.service
        cfg=$root/pool.json
        ;;
    worker)
        root=/opt/browser-identities-hk
        unit=ai-browser-hk.service
        cfg=$root/cfg/worker.json
        ;;
    *) exit 2 ;;
esac
[[ "$rev" =~ ^[a-f0-9]{40}$ && "$release" == "$root/releases/$rev" ]]
state=$root/rollouts/exits-$rev
cd "$root"
idle() {
    if [[ "$1" == manager ]]; then
        [[ -z "$(ss -Htn state established '( sport = :18995 )')" ]] || return 1
        venv/bin/python -B - <<'PY'
import sqlite3
db = sqlite3.connect('file:state/browser.sqlite3?mode=ro', uri=True)
if db.execute("SELECT 1 FROM profiles WHERE desired='running' OR state IN ('running','starting','stopping','unknown') OR pending IS NOT NULL LIMIT 1").fetchone():
    raise SystemExit("A desktop or identity transition is active")
PY
    else
        local ns
        ns=$(printf %s "$root/state/profiles" | sha256sum | cut -c1-12)
        local active
        active=$(assets/runc --root "/run/ai-browser-$ns" list -q) || return 1
        [[ -z "$active" ]] || return 1
    fi
}
install_release() {
    local dest=$1 input=$2
    install -m 0600 "$input" "$cfg.next.$$"
    mv -Tf "$cfg.next.$$" "$cfg"
    ln -s "$dest" "$state/link.$$"
    mv -Tf "$state/link.$$" "$root/current"
    systemctl start "$unit"
    for _ in {1..35}; do
        if [[ "$unit" == browser-identities.service ]]; then
            if [[ "$(curl -s --noproxy '*' --max-time 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:18995/api/browser/session || :)" == 401 ]]; then
                return 0
            fi
        elif ss -Hlnt '( sport = :19780 )' | grep -q '127.0.0.1:19780'; then
            return 0
        fi
        sleep .4
    done
    return 1
}
restore() {
    systemctl stop "$unit"
    install_release "$(cat "$state/prior")" "$state/prior.json"
}
case "$2" in
    apply)
        [[ -s "$state/next.json" && ! -e "$state/prior" && -L current ]]
        cmp "$cfg" "$state/base.json"
        systemctl is-active --quiet "$unit"
        idle "$1"
        cp -p "$cfg" "$state/prior.json"
        readlink -f current > "$state/prior"
        trap 'trap - ERR; restore; exit 1' ERR
        systemctl stop "$unit"
        if ! idle "$1"; then restore; exit 1; fi
        install_release "$release" "$state/next.json"
        trap - ERR
        ;;
    rollback)
        [[ "$(readlink -f current)" == "$release" ]]
        cmp "$cfg" "$state/next.json"
        idle "$1"
        restore
        ;;
    *) exit 2 ;;
esac
systemctl is-active "$unit"
readlink -f current
