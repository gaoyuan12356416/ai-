#!/usr/bin/env bash
set -euo pipefail
base=${1:-/mnt/data-disk/social-daily-incremental-20261210}
current=/opt/youtube-publisher-daily-report/current
previous=$(cat "$base/backup/previous-release")
test -d "$previous"
test "$(readlink -f "$current")" = "$base/candidate"
link="$current.rollback.$$"
ln -s "$previous" "$link"
mv -Tf "$link" "$current"
python3 -B "$base/candidate/scripts/install_social_fb_changes.py" /mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3 --disable
readlink -f "$current"
