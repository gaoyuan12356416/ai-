#!/bin/bash
# First installation only. Stage via git archive of an exact, already-pushed commit.
set -euo pipefail
umask 077
base=/mnt/data-disk/mobo-socialkite
root=$(cd "$(dirname "$0")/../.." && pwd -P)
src=$root/ops/mobo_socialkite
rev=$(cat "$root/VERSION")
test "$root" = "$base/releases/$rev"
test "$(findmnt -n -o UUID --target "$base")" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
test "$(id -u)" = 0
exec 8>"$base/install.lock"
flock -n 8
unit=/etc/systemd/system/mobo-socialkite.service
zones=/etc/nginx/conf.d/mobo-socialkite-zones.conf
location=/etc/nginx/default.d/mobo-socialkite.conf
backup=$base/backups/$rev
for f in "$unit" "$zones" "$location" "$base/current"; do
    if test -e "$f" || test -L "$f"; then echo "Existing deployment at $f"; exit 1; fi
done
test -z "$(ss -ltnH 'sport = :8875')"
nginx -t
systemctl is-active --quiet nginx
install -d -m 0700 "$backup"
cp -p /etc/nginx/nginx.conf "$backup/nginx.conf.before"
sha256sum /etc/nginx/nginx.conf >"$backup/base.sha256"
printf '%s\n' "$unit" "$zones" "$location" "$base/current" >"$backup/absent.before"
systemctl show nginx moboreels-library -p Id -p MainPID -p ActiveState >"$backup/services.before"
if ! id mobo-socialkite >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin mobo-socialkite
fi
test "$(id -u mobo-socialkite)" != 0
install -d -m 0700 -o mobo-socialkite -g mobo-socialkite "$base/state"
python3 -B - <<'PY'
from pathlib import Path
import os, secrets
path=Path('/etc/mobo-socialkite.env')
if not path.exists():
    with path.open('x') as fp:
        fp.write('SOCIALKITE_TOKEN=sk_mobo_'+secrets.token_urlsafe(32)+'\n')
        fp.flush()
        os.fsync(fp.fileno())
assert path.stat().st_mode & 0o077 == 0 and path.stat().st_uid == 0
PY
ln -s "$root" "$base/current"
install -m 0644 "$src/mobo-socialkite.service" "$unit"
systemctl daemon-reload
systemctl enable --now mobo-socialkite.service
for n in {1..30}; do
    if curl -fsS --max-time 2 http://127.0.0.1:8875/health 2>/dev/null | grep -Fq "$rev"; then break; fi
    sleep 1
done
curl -fsS --max-time 3 http://127.0.0.1:8875/health | grep -F "$rev"
echo
install -m 0644 "$src/zones.conf" "$zones"
install -m 0644 "$src/location.conf" "$location"
if ! nginx -t; then
    mv "$location" "$backup/unapplied-location.conf"
    mv "$zones" "$backup/unapplied-zones.conf"
    exit 1
fi
sha256sum "$unit" "$zones" "$location" >"$backup/installed.sha256"
systemctl reload nginx
systemctl is-active nginx mobo-socialkite moboreels-library
echo "Loaded $rev; baseline $backup"
