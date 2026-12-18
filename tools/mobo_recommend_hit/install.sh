#!/bin/bash
# First installation. Run from the directory extracted from the verified GitHub commit.
set -euo pipefail
umask 077
base=/mnt/data-disk/mobo-recommend-hit
unit=mobo-recommend-hit
root=/opt/$unit
release=$(pwd -P)
sha=$(basename "$release")
[[ $sha =~ ^[a-f0-9]{40}$ && $release == "$base/releases/$sha" ]]
[[ $(findmnt -n -o UUID --mountpoint /mnt/data-disk) == 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8 ]]
[[ $(git --git-dir="$base/upstream.git" rev-parse FETCH_HEAD) == "$sha" ]]
for file in watch.py channel.py "$unit.service" "$unit.timer" rollback.sh install.sh; do
  [[ $(git hash-object --no-filters "$file") == "$(git --git-dir="$base/upstream.git" rev-parse "$sha:tools/mobo_recommend_hit/$file")" ]]
done
backup=$base/backups/$sha
mkdir -p "$base/backups" "$base/state" "$root"
# Do not overwrite a concurrent installation.
for obj in "$root/current" "/etc/systemd/system/$unit.service" "/etc/systemd/system/$unit.timer"; do
  [[ ! -e $obj && ! -L $obj ]]
done
mkdir "$backup"
printf '%s\n' "$release" > "$backup/release"
printf 'First installation. No previous current symlink or unit files.\n' > "$backup/before.txt"
systemctl show -p Id -p MainPID -p ActiveState moboreels-library fb-auto-post-service x-tag-auto x-tag-gateway >> "$backup/before.txt"
install -m 0700 rollback.sh "$backup/rollback.sh"
sha256sum watch.py channel.py "$unit.service" "$unit.timer" > "$backup/sha256"
printf 'backup=%s\n' "$backup"
ln -s "$release" "$root/current"
for kind in service timer; do
  install -m 0644 "$unit.$kind" "/etc/systemd/system/$unit.$kind"
done
systemctl daemon-reload
systemctl enable --now "$unit.timer"
systemctl is-active "$unit.timer"
