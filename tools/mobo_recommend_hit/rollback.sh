#!/bin/bash
# Use the copy in backups/<commit>. Leave receipts and all accepted tasks untouched.
set -euo pipefail
backup=$(dirname "$(readlink -f "$0")")
release=$(cat "$backup/release")
unit=mobo-recommend-hit
link=/opt/$unit/current
[[ $(readlink -f "$link") == "$release" ]]
(cd "$release" && sha256sum -c "$backup/sha256")
for kind in service timer; do
  file=/etc/systemd/system/$unit.$kind
  if [[ -e $file ]]; then cmp "$release/$unit.$kind" "$file"; fi
done
systemctl disable --now "$unit.timer"
# Never interrupt the oneshot between durable intent and receipt.
while systemctl show -p ActiveState --value "$unit.service" | grep -Eq '^(activating|active|deactivating)$'; do sleep 2; done
for kind in service timer; do
  file=/etc/systemd/system/$unit.$kind
  if [[ -e $file ]]; then cmp "$release/$unit.$kind" "$file" && unlink "$file"; fi
done
[[ $(readlink -f "$link") == "$release" ]]
unlink "$link"
systemctl daemon-reload
echo 'Removed only the new timer, oneshot and release link. All ledgers retained.'
