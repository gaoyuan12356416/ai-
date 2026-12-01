#!/usr/bin/env bash
set -euo pipefail

export TZ=Asia/Shanghai

cd /root/codex_test
mkdir -p /root/codex_test/logs

/usr/bin/flock -n /tmp/short_drama_monthly_report.lock \
  /usr/bin/python3 /root/codex_test/generate_april_short_drama_csvs.py --send-feishu "$@"
