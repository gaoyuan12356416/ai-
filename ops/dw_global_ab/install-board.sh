#!/bin/bash
# Run from a new, verified Git release after unit tests and a read-only warm build.
set -euo pipefail
B=/mnt/data-disk/dw-global-ab-20261228
R=$(dirname "$(readlink -f "$0")")
cd "$R"
test "$R" = "$B/releases/${R##*/}"
test "$(findmnt -no UUID /mnt/data-disk)" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
P=$B/backup/board-${R##*/}
N=/etc/nginx/default.d/dw-ab-report.conf
U=/etc/systemd/system/dwab28-board
old=$B/releases/f472460ba287d624139fcc47d3f450a663c12d1c
point() {
    ln -s "$1" "$B/.report-switch-$$"
    mv -Tf "$B/.report-switch-$$" "$B/current"
}
withdraw() {
    # Leave other releases, the experiment window, revenue snapshots and receipts intact.
    if [ -f "$N" ]; then cmp "$R/dw-ab-report.conf" "$N"; fi
    for kind in service timer; do
        if [ -f "$U.$kind" ]; then cmp "$R/dwab28-board.$kind" "$U.$kind"; fi
    done
    if [ -f "$U.timer" ]; then systemctl disable --now dwab28-board.timer; fi
    if [ "$(readlink -f "$B/current")" = "$R" ]; then point "$old"; fi
    if [ -f "$N" ]; then
        mv "$N" "$P/withdrawn-nginx.conf"
        nginx -t && systemctl reload nginx
    fi
    for kind in service timer; do
        if [ -f "$U.$kind" ]; then mv "$U.$kind" "$P/withdrawn.$kind"; fi
    done
    systemctl daemon-reload
    systemctl is-active nginx dwab28-digest.timer
}
case "$1" in
  rollback)
    test -f "$P/before"
    test "$(readlink -f "$B/current")" = "$R"
    test "$(cat "$P/before")" = "$old"
    withdraw
    ;;
  apply)
    test "$(readlink -f "$B/current")" = "$old"
    test ! -e "$N" && test ! -e "$U.timer" && test ! -e "$U.service" || exit 1
    test -s "$B/board/index.html"
    for name in split.py maps.conf routes.conf release.py dwab28.service dwab28-digest.service dwab28-digest.timer dwab28-retire.service; do
        cmp "$R/$name" "$old/$name"
    done
    mkdir -m700 "$P"
    readlink -f "$B/current" >"$P/before"
    cp -p "$old/report.py" "$P/report.py"
    sha256sum "$R"/* >"$P/deployed.sha256"
    systemctl show -p MainPID -p ActiveState -p NextElapseUSecRealtime nginx dwab28 dwab28-digest.timer dwab28-retire.timer >"$P/services-before"
    trap 'trap - ERR; withdraw; exit 1' ERR
    install -m644 dw-ab-report.conf "$N"
    nginx -t
    install -m644 dwab28-board.service dwab28-board.timer /etc/systemd/system/
    systemctl daemon-reload
    point "$R"
    systemctl reload nginx
    systemctl enable --now dwab28-board.timer
    systemctl is-active nginx dwab28-digest.timer dwab28-board.timer
    trap - ERR
    ;;
  *) exit 2 ;;
esac
