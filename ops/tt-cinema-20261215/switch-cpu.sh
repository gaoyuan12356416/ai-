#!/bin/bash
# Switch the promotion runtime without changing the static picker or queue.
set -euo pipefail
r=/mnt/data-disk/tt-promotion-releases/20261215-cinema-bde3a53e
cd "$r"
test "$(findmnt -no UUID /mnt/data-disk)" = "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8"
exec 9>../promotion-update.lock
flock -w 75 9
current=/opt/tt-promotion/current
base=$(cat base)
sha=bde3a53e96456c680ec3563c8f6ddae289a18d22
candidate=$r/promotion-$sha
service=tt-promotion.service
health=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
action=$1
case "$action" in
    activate) from=$base; to=$candidate ;;
    rollback) from=$candidate; to=$base ;;
    *) exit 2 ;;
esac
test "$(readlink -f "$current")" = "$from"
file=features/tt_auto_posts/publisher.py
git --git-dir=git show "$sha^:$file" | cmp - "$base/$file"
git --git-dir=git show "$sha:$file" | cmp - "$candidate/$file"
cmp -s before-publisher.py "$base/$file"
python3 -B - "$base" "$candidate" "$file" <<'PY'
import os, sys, hashlib
from pathlib import Path
def inventory(root):
    return {str(p.relative_to(root)): ("symlink", os.readlink(p)) if p.is_symlink() else
            hashlib.sha256(p.read_bytes()).hexdigest()
            for p in Path(root).rglob("*") if "__pycache__" not in p.parts and
            (p.is_symlink() or p.is_file())}
a, b = map(inventory, sys.argv[1:3])
assert {k for k in set(a)|set(b) if a.get(k) != b.get(k)} == {sys.argv[3]}
PY
timers=(tt-promotion-{run,copy,profile,homepage-bios,legacy-receipts}.timer)
systemctl is-active "$service"
for t in "${timers[@]}"; do systemctl is-active --quiet "$t"; done
curl -fsS --max-time 5 http://127.0.0.1:18834/health |
    python3 -c 'import sys,json;h=json.load(sys.stdin);assert h["media_mode"]=="direct_outro" and h["status"]=="ok" and h["asset_identity_ready"]'
if [[ $action == activate ]]; then
    test "$(grep -c 'cinema-v1 ok' evidence/candidate-dryrun.log)" = 4
    test "$(grep -c 'unchanged ok' evidence/candidate-dryrun.log)" = 5
fi
python3 "$health" snapshot --lane tt --output "$r/evidence/before-$action.json" > "$r/evidence/before-$action.log"
point() {
    ln -s "$1" /opt/tt-promotion/.cinema-$$
    mv -Tf /opt/tt-promotion/.cinema-$$ "$current"
}
restore_timers() {
    python3 "$health" restore --baseline "$r/evidence/before-$action.json" --wait-seconds 25 \
        --output "$r/evidence/$1-$action.json" > "$r/evidence/$1-$action.log"
}
recover() {
    trap - ERR
    set +e
    if [[ $(readlink -f "$current") == "$to" ]]; then
        point "$from"
        systemctl restart "$service"
        restore_timers recovered
    fi
    exit 1
}
for ((i=0;i<120;i++)); do
    if [[ -z "$(ss -Htn state established '( sport = :18920 )')" ]];then break;fi
    sleep 1
done
test -z "$(ss -Htn state established '( sport = :18920 )')"
test "$(readlink -f "$current")" = "$from"
trap recover ERR
point "$to"
systemctl restart "$service"
for ((i=0;i<50;i++)); do
    if curl -fsS --max-time 2 http://127.0.0.1:18920/health -o "evidence/health-$action.json" 2>/dev/null;then break;fi
    sleep .5
done
curl -fsS --max-time 5 http://127.0.0.1:18920/health | python3 -c 'import sys,json;assert json.load(sys.stdin)["ok"]'
pid=$(systemctl show -p MainPID --value "$service")
test "$(readlink -f /proc/"$pid"/cwd)" = "$to"
restore_timers after
python3 -c 'import json,sys;h=json.load(open(sys.argv[1]));assert h["ok"] and not h["restore_errors"];print("scheduler checks",len(h["checks"]))' "evidence/after-$action.json"
if [[ $action == activate ]]; then
    python3 -B - "$current" < evidence/check-cinema.txt | tee evidence/live-check.log
fi
systemctl is-active "$service"
for t in "${timers[@]}";do systemctl is-active --quiet "$t";done
trap - ERR
echo "TT promotion $action verified, PID $pid"
