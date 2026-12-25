#!/bin/bash
# Switch only the coordinator. ExecStop runs the installed lease-aware drain.
set -euo pipefail
umask 077
D=$(cd "$(dirname "$0")" && pwd)
cd "$D"
mode=${1:?deploy or rollback}
link=/opt/pipeline-dispatch/current
unit=pipeline-coordinator.service
h=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
drain=/mnt/data-disk/coordinator-render-handoff-20261120/source-0c4cab2b/scripts/pipeline_service_drain.py
base=$(cat previous)
case "$mode" in
 deploy) from=$base; to=$D/candidate;;
 rollback) from=$D/candidate; to=$base;;
 *) exit 2;;
esac
test "$(readlink -f "$link")" = "$from"
test "$(readlink -f /proc/$(systemctl show -p MainPID --value "$unit")/cwd)" = "$from"
test -s backup/dispatch.sqlite3
(cd "$base"; sha256sum --quiet -c "$D/backup/before.sha256")
(cd "$D/candidate"; sha256sum --quiet -c "$D/verify/after.sha256")
p=$D/verify/$mode-$(date +%s)
echo "$p" > "$mode-latest"
exec >> "$p.log" 2>&1
date -Is
systemctl is-active "$unit"
curl -fsS --max-time 8 http://127.0.0.1:18846/health >/dev/null
python3 "$h" snapshot --lane coordinator --output "$p-before.json" > "$p-snap.log"
python3 "$drain" status --preview-restart --unit="$unit" > "$p-drain.json"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));assert not d["held"];print("draining",len(d["pending"]),"continuing renders",len(d["continuing_renders"]))' "$p-drain.json"
test "$(readlink -f "$link")" = "$from"
ln -s "$to" "$link.yt-$$"
mv -Tf "$link.yt-$$" "$link"
systemctl restart "$unit"
systemctl is-active "$unit"
test "$(readlink -f /proc/$(systemctl show -p MainPID --value "$unit")/cwd)" = "$to"
python3 "$h" restore --baseline "$p-before.json" --wait-seconds 25 --output "$p-after.json" > "$p-restore.log"
curl -fsS --max-time 8 http://127.0.0.1:18846/health | python3 -c 'import json,sys; assert json.load(sys.stdin)["ok"]'
systemctl show "$unit" -p MainPID -p ActiveState -p NRestarts
date -Is
echo "verified $mode"
