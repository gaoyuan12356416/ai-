#!/bin/bash
# Activate or roll back a staged composite runtime. Never restore publishing databases.
set -euo pipefail
release=$(cd "${2:?release directory}" && pwd)
mode=${1:?activate or rollback}
cd "$release"
exec 9>/mnt/data-disk/tt-promotion-releases/promotion-update.lock
flock -w 45 9
old_accounts=$(cat backup/previous-accounts)
old_promotion=$(cat backup/previous-promotion)
drop=/etc/systemd/system/socialkit-tiktok-account-sync.service.d/tt-channel-identities.conf
ver=/etc/systemd/system/tt-accounts.service.d/zz-directory-version.conf
if [[ "$mode" == activate ]]; then
  accounts=$release/accounts
  promotion=$release/promotion
  [[ $(readlink -f /opt/tt-accounts/current) == "$old_accounts" ]]
  [[ $(readlink -f /opt/tt-promotion/current) == "$old_promotion" ]]
  [[ ! -e $drop && ! -e $ver ]]
elif [[ "$mode" == rollback ]]; then
  accounts=$old_accounts
  promotion=$old_promotion
  [[ $(readlink -f /opt/tt-accounts/current) == "$release/accounts" ]]
  [[ $(readlink -f /opt/tt-promotion/current) == "$release/promotion" ]]
  cmp "$drop" stage/ops/tt-accounts/legacy-identity-export.conf
  cmp "$ver" stage/version.conf
else
  exit 2
fi
for side in public service; do
  dir=/usr/share/nginx/html
  [[ $side == public ]] || dir=/root/drama_material_service/static
  for file in tt-promotion-channels.{js,html}; do
    cmp -s "$dir/$file" "backup/$side/$file" || cmp "$dir/$file" "stage/static/$file"
  done
done
health=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
python3 "$health" snapshot --lane tt --output "$release/schedulers-before-$mode.json" >"health-before-$mode.log"
timer=$(systemctl is-active tt-promotion-run.timer || true)
restore() {
  if [[ $timer == active ]]; then systemctl start tt-promotion-run.timer; fi
  python3 "$health" restore --baseline "$release/schedulers-before-$mode.json" --wait-seconds 25 \
    --output "$release/schedulers-after-$mode.json" >"health-after-$mode.log"
}
trap restore EXIT
systemctl stop tt-promotion-run.timer
for _ in {1..120}; do
  [[ $(systemctl show tt-promotion-run.service -p MainPID --value) == 0 && -z $(ss -Htn state established '( sport = :18981 or sport = :18920 )') ]] && break
  sleep .5
done
[[ $(systemctl show tt-promotion-run.service -p MainPID --value) == 0 ]]
[[ -z $(ss -Htn state established '( sport = :18981 or sport = :18920 )') ]]
if [[ $mode == activate ]]; then
  mkdir -p "$(dirname "$drop")" "$(dirname "$ver")"
  install -m 0644 stage/ops/tt-accounts/legacy-identity-export.conf "$drop"
  install -m 0644 stage/version.conf "$ver"
else
  rm -- "$drop" "$ver"
fi
systemctl daemon-reload
for svc in tt-accounts tt-promotion; do
  next=$accounts
  [[ $svc == tt-accounts ]] || next=$promotion
  ln -s "$next" "/opt/$svc/.directory-$$"
  mv -Tf "/opt/$svc/.directory-$$" "/opt/$svc/current"
done
systemctl restart tt-accounts.service tt-promotion.service
for port in 18981 18920; do
  for _ in {1..35}; do
    curl -fsS --max-time 2 "http://127.0.0.1:$port/health" >"health-$mode-$port.json" 2>/dev/null && break
    sleep .4
  done
  python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["ok"]' "health-$mode-$port.json"
done
for side in public service; do
  dir=/usr/share/nginx/html
  [[ $side == public ]] || dir=/root/drama_material_service/static
  for file in tt-promotion-channels.{js,html}; do
    src=stage/static/$file
    [[ $mode == activate ]] || src=backup/$side/$file
    tmp=$(mktemp "$dir/.directory-XXXXXXXX")
    cp --preserve=mode,ownership "$dir/$file" "$tmp"
    cat "$src" >"$tmp"
    mv -Tf "$tmp" "$dir/$file"
  done
done
restore
trap - EXIT
echo "$mode complete"
