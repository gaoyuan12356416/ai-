#!/bin/bash
# Scoped rollback for the first gateway release, with state and key retained.
set -euo pipefail
umask 077
base=/mnt/data-disk/mobo-socialkite
root=$(cd "$(dirname "$0")/../.." && pwd -P)
src=$root/ops/mobo_socialkite
rev=$(cat "$root/VERSION")
test "$root" = "$base/releases/$rev"
test "$(readlink -f "$base/current")" = "$root"
exec 8>"$base/install.lock"
flock -n 8
unit=/etc/systemd/system/mobo-socialkite.service
zones=/etc/nginx/conf.d/mobo-socialkite-zones.conf
location=/etc/nginx/default.d/mobo-socialkite.conf
for f in "$unit" "$zones" "$location"; do
    grep -Fqx "$f" "$base/backups/$rev/absent.before"
done
cmp "$unit" "$src/mobo-socialkite.service"
if test -e "$zones"; then cmp "$zones" "$src/zones.conf"; fi
if test -e "$location"; then cmp "$location" "$src/location.conf"; fi
out=$base/backups/$rev/retired-$(date +%s)
mkdir "$out"
if test -e "$location"; then mv "$location" "$out/location"; fi
if test -e "$zones"; then mv "$zones" "$out/zones"; fi
if ! nginx -t || ! systemctl reload nginx; then
    if test -f "$out/zones"; then mv "$out/zones" "$zones"; fi
    if test -f "$out/location"; then mv "$out/location" "$location"; fi
    exit 1
fi
# No forced termination. The server closes the listener and joins outstanding workers on SIGTERM.
systemctl disable --now mobo-socialkite.service
mv "$unit" "$out/unit"
unlink "$base/current"
systemctl daemon-reload
echo "Gateway removed. Retained ledger, receipts and key."
