#!/usr/bin/env bash
set -euo pipefail
base=$(cd "$(dirname "$0")" && pwd -P)
current=/opt/youtube-publisher-daily-report/current
previous=$(cat "$base/backup/previous-release")
test -f "$previous/scripts/youtube_publisher_daily_report.py"
test "$(readlink -f "$current")" = "$base/release"
ln -s "$previous" "$current.rollback.$$"
mv -Tf "$current.rollback.$$" "$current"
readlink -f "$current"
