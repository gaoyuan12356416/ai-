#!/usr/bin/env bash
# Add/remove only the standalone daily timer. Never interrupt a running batch.
set -euo pipefail
umask 077
action=${1:?apply or rollback}
stage=$(cd "$(dirname "$0")/../.." && pwd -P)
sha=$(basename "$stage")
root=$(dirname "$stage")
unit=popkon-wowio-daily
dir=/etc/systemd/system
ops=ops/popkon-wowio-covers
audit="$root/timer-$sha"
cd /root/drama_material_service
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
[[ "$(findmnt -n -o UUID --mountpoint /mnt/data-disk)" == 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8 ]]
case "$action" in
apply)
  for f in features/{__init__,screenshot_products,cover_material_source,daily_screenshot}.py scripts/{auto_submit_cover_synthesis,test_daily_screenshot}.py "$ops"/{run.py,daily.py,install-daily.sh,$unit.service,$unit.timer}; do
    test "$(git hash-object "$stage/$f")" = "$(git --git-dir="$root/repo.git" rev-parse "$sha:$f")"
  done
  for ext in service timer; do
    [[ ! -e "$dir/$unit.$ext" && ! -L "$dir/$unit.$ext" ]]
    [[ "$(systemctl show -p LoadState --value "$unit.$ext" || :)" == not-found ]]
  done
  mkdir "$audit"
  date -Is > "$audit/created"
  printf 'Both unit files absent before installation.\n' > "$audit/before.txt"
  sha256sum app.py features/{cover_material_source,screenshot_products}.py scripts/{auto_submit_cover_synthesis.py,run_auto_cover_synthesis.sh} > "$audit/main.sha256"
  systemctl show -p Id -p MainPID drama-material-api drama-material-job-worker codex-screenshot-{batch,batch-burst,migrated-primary,migrated-burst} > "$audit/before.pid"
  crontab -l | grep -F 'scripts/run_auto_cover_synthesis.sh' > "$audit/cover-cron.txt"
  sed "s|@STAGE@|$stage|g" "$stage/$ops/$unit.service" > "$audit/$unit.service"
  cp "$stage/$ops/$unit.timer" "$audit/$unit.timer"
  for ext in service timer; do install -m 0644 "$audit/$unit.$ext" "$dir/$unit.$ext"; done
  sha256sum "$dir/$unit.service" "$dir/$unit.timer" > "$audit/installed.sha256"
  systemctl daemon-reload
  systemctl enable --now "$unit.timer"
  systemctl is-active "$unit.timer"
  systemctl is-enabled "$unit.timer"
  systemctl list-timers --no-pager "$unit.timer"
  ;;
rollback)
  sha256sum -c "$audit/installed.sha256"
  systemctl disable --now "$unit.timer"
  while [[ $(systemctl show -p ActiveState --value "$unit.service") =~ ^(activating|active|deactivating|reloading)$ ]]; do sleep 5; done
  mkdir "$audit/removed"
  for ext in service timer; do mv -- "$dir/$unit.$ext" "$audit/removed/"; done
  systemctl daemon-reload
  date -Is > "$audit/rolled-back"
  ;;
*) exit 2 ;;
esac
