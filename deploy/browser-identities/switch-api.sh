#!/usr/bin/env bash
# Use the host's scoped ExecStop drain and original release-on-ready unit hooks.
set -euo pipefail
umask 077
log=$1
mkdir -p "$log"
health=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
systemctl is-active --quiet drama-material-job-worker.service
python3 "$health" snapshot --lane youtube --output "$log/before.json" > "$log/snapshot.log"
rc=0
bash /root/drama_material_service/scripts/safe_restart_drama_api.sh > "$log/restart.log" 2>&1 || rc=$?
python3 "$health" restore --lane youtube --baseline "$log/before.json" --wait-seconds 25 --output "$log/after.json" > "$log/restore.log"
python3 "$health" check --lane youtube --wait-seconds 5 > "$log/check.log"
systemctl is-active --quiet drama-material-api.service
exit "$rc"
