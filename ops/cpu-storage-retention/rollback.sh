#!/bin/bash
# Undo the initial timer installation without touching archives, logs or live data.
set -euo pipefail
base=/mnt/data-disk/storage-maintenance/daily
here=$(cd -P -- "$(dirname -- "$0")" && pwd -P)
name=cpu-storage-retention
units=/etc/systemd/system
test "$(readlink -f "$base/current")" = "$here"
test "$(cat "$base/initial-install")" = "$here"
for ext in timer service; do
    cmp "$here/$name.$ext" "$units/$name.$ext"
done
systemctl disable --now "$name.timer"
case "$(systemctl show "$name.service" -p ActiveState --value)" in
    inactive|failed) ;;
    *) echo 'Timer disabled. Let the running maintenance job finish and invoke this rollback again.'; exit 2 ;;
esac
unlink "$units/$name.timer"
unlink "$units/$name.service"
unlink "$base/current"
systemctl daemon-reload
echo 'Initial timer installation removed. All retained data, logs and releases remain available.'
