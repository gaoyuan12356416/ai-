#!/usr/bin/env bash
# New disposable disk only. Never attach real user data, VNC or a network during setup.
set -euo pipefail
umask 077
pilot=$1
image=$2
test "$pilot" = /mnt/data-disk/browser-identities/pilots/r01-windows-20261229
test "$(findmnt -n -o UUID -T "$pilot")" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
test "$(cat "$pilot/pilot-id")" = R01-windows-20261229
test "$(docker image inspect --format '{{.Id}}' "$image")" = "$image"
src=$(cd "$(dirname "$0")" && pwd -P)
vm="$pilot/vm"
test "$(realpath "$vm")" = "$vm"
test ! -e "$vm/installation.started"
test ! -e "$vm/system.qcow2"
test "$(stat -c %s "$pilot/media/windows.iso")" = 5044094976
test "$(stat -c %s "$pilot/media/chrome.msi")" = 177389568
opts=(--network none --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges
      --read-only --init --cpus=2 --cpu-shares=128 --pids-limit 128
      --mount "type=bind,src=$src,dst=/opt/pilot,readonly"
      --mount "type=bind,src=$vm,dst=/vm"
      --mount "type=bind,src=$pilot/media/windows.iso,dst=/media/windows.iso,readonly"
      --log-opt max-size=1m --log-opt max-file=2)
docker run --rm "${opts[@]}" --memory=1024m --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=256m \
    --mount "type=bind,src=$pilot/media/chrome.msi,dst=/media/chrome.msi,readonly" \
    "$image" python3 /opt/pilot/media.py
docker run -d --name browser-r01-win-setup "${opts[@]}" --memory=5500m --memory-swap=5500m \
    --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=128m "$image" python3 /opt/pilot/guest.py install
