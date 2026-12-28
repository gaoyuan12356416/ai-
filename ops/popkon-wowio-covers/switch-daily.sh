#!/usr/bin/env bash
# The existing cron picks up the profiles. Only the API caches the two product maps.
set -euo pipefail
umask 077
action="${1:?apply or rollback}"
stage="$(cd "$(dirname "$0")/../.." && pwd -P)"
root="$(dirname "$stage")"
sha="$(basename "$stage")"
case "$action" in apply|rollback) ;; *) exit 2 ;; esac
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
[[ "$(findmnt -n -o UUID --mountpoint /mnt/data-disk)" == 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8 ]]
cd /root/drama_material_service
audit="$root/$action-$sha-$(date +%Y%m%d-%H%M%S)"
backup="$root/before-$sha"
mkdir -p "$audit"
exec >>"$audit/switch.log" 2>&1
echo "start $(date -Is) $action $sha"
files=(features/cover_material_source.py features/screenshot_products.py scripts/auto_submit_cover_synthesis.py)
extra=features/daily_screenshot.py
guard=/opt/x-upload-continuity/current/scripts/pipeline_service_drain.py
support=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
for f in "${files[@]}" "$extra"; do
  test "$(git hash-object "$stage/$f")" = "$(git --git-dir="$root/repo.git" rev-parse "$sha:$f")"
done
# Avoid even a short service handoff while a long-running X claim is active.
# No hold is taken here. The normal systemd ExecStop hook still serializes new claims.
while true; do
  python3 -B "$guard" status --unit=drama-material-api.service >"$audit/admission.json"
  if python3 -B - "$audit/admission.json" <<'PY'
import json,sqlite3,sys
info=json.load(open(sys.argv[1]))
db=sqlite3.connect("file:data/drama_material_jobs.sqlite3?mode=ro",uri=True)
busy=db.execute("select count(*) from drama_screenshot_job where status not in ('done','failed')").fetchone()[0]
sys.exit(int(bool(busy or info['held'] or info['pending'])))
PY
  then break; fi
  sleep 6
done
exec 9>logs/auto_cover_synthesis.lock
flock -x 9
systemctl is-active --quiet drama-material-api.service
test "$(git hash-object scripts/run_auto_cover_synthesis.sh)" = b01844b50d7d564bd506b9ed5b7210b03ecaeb24
test "$(git hash-object scripts/safe_restart_drama_api.sh)" = c574fe9b1e296148b3431ef84ead3f20da2d15e5
crontab -l | grep -F 'scripts/run_auto_cover_synthesis.sh' > "$audit/cover-cron.txt"
systemctl show -p MainPID drama-material-api.service > "$audit/before.pid"
sha256sum app.py scripts/run_auto_cover_synthesis.sh > "$audit/unchanged.sha256"
workers=(codex-screenshot-batch codex-screenshot-batch-burst codex-screenshot-migrated-primary codex-screenshot-migrated-burst drama-material-job-worker)
systemctl show -p Id -p MainPID "${workers[@]}" > "$audit/workers-before.txt"
install_file() {
  local f=$1 source=$2 mode=0644
  [[ "$f" != scripts/* ]] || mode=0755
  install -m "$mode" "$source/$f" "$f.new.$BASHPID"
  mv -f -- "$f.new.$BASHPID" "$f"
}
if [[ $action = apply ]]; then
  test "$(git hash-object features/cover_material_source.py)" = e39e54b069cdd0f399e50fd08d74635815c00c2a
  test "$(git hash-object features/screenshot_products.py)" = 57b6d2f53e8996ae1a574b425634496cbca7373f
  test "$(git hash-object scripts/auto_submit_cover_synthesis.py)" = 40dc7367d27e985f8b1aafa73c76958002f220d7
  test ! -e "$extra"
  mkdir "$backup"
  cp -p --parents "${files[@]}" "$backup/"
  sha256sum "${files[@]}" >"$backup/old.sha256"
  (cd "$backup" && sha256sum -c old.sha256)
  (cd "$stage" && sha256sum "${files[@]}" "$extra") >"$backup/new.sha256"
  cp "$audit/cover-cron.txt" "$backup/"
  for f in "$extra" "${files[@]}"; do install_file "$f" "$stage"; done
  sha256sum -c "$backup/new.sha256"
else
  sha256sum -c "$backup/new.sha256"
  (cd "$backup" && sha256sum -c old.sha256)
  for f in "${files[@]}"; do install_file "$f" "$backup"; done
  mv -- "$extra" "$audit/daily_screenshot.py"
  sha256sum -c "$backup/old.sha256"
fi
echo "files ready $(date -Is)"
python3 -B "$support" run --lane youtube --audit-dir "$audit/support" -- bash scripts/safe_restart_drama_api.sh >"$audit/service.log" 2>&1
systemctl show -p MainPID drama-material-api.service > "$audit/after.pid"
systemctl is-active drama-material-api.service
python3 -B "$guard" status --unit=drama-material-api.service >"$audit/resumed.json"
python3 -B "$support" check --lane youtube --wait-seconds 25 --output "$audit/health.json"
sha256sum -c "$audit/unchanged.sha256"
systemctl show -p Id -p MainPID "${workers[@]}" > "$audit/workers-after.txt"
diff -u "$audit/workers-before.txt" "$audit/workers-after.txt"
crontab -l | grep -F 'scripts/run_auto_cover_synthesis.sh' | diff -u "$audit/cover-cron.txt" -
echo "finished $(date -Is)"
