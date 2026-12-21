#!/usr/bin/env bash
# Only the two landing readers, their static assets, and the two Nginx maps.
# Use the digest-checked installer that backs up these independent production trees.
set -euo pipefail
cd "$(dirname "$0")"
base=$PWD
test "$(findmnt -no UUID /mnt/data-disk)" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
mode=${1:?expected apply or rollback}
case $mode in
  apply) from=before; to=after ;;
  rollback) from=after; to=before ;;
  *) exit 2 ;;
esac

change_reports() {
  local tag=$1 unit='' port=''
  case $tag in
    tt) unit=tt-landing-report; port=18946 ;;
    yt) unit=yt-landing; port=18959 ;;
  esac
  if [ -n "$unit" ]; then
    # Both listeners handle reads only. Finish any current responses first.
    while [ -n "$(ss -Htn state established "( sport = :$port )")" ]; do sleep 0.2; done
  fi
  python3 -B - "$base" "$tag" "$mode" <<'PY'
from pathlib import Path
import sys
base, tag, mode = sys.argv[1:]
sys.path.insert(0, '/mnt/data-disk/ai-public-links/releases/30114a9f3b306e710a7286a9e17f4eefcb0e8cfa')
from integrate import install
paths = {'tt':'/mnt/data-disk/tt-landing-analytics/current',
         'yt':'/mnt/data-disk/yt-landing/current',
         'api':'/root/drama_material_service/static', 'public':'/usr/share/nginx/html'}
install(Path(base)/'reports',tag,Path(paths[tag]).resolve(),rollback=mode=='rollback')
PY
  if [ -n "$unit" ]; then
    systemctl restart "$unit"
    for n in {1..50}; do
      status=$(curl -s --max-time 2 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/api/social-analytics/$tag-landing" || :)
      if [ "$status" = 401 ]; then systemctl is-active "$unit"; return; fi
      sleep 0.2
    done
    echo "$unit did not return the expected authentication challenge" >&2
    return 1
  fi
}

change_maps() (
  cd edge
  files="tt-landing-experiment.conf yt-landing.conf"
  for f in $files; do
    cmp -s "$from/$f" "/etc/nginx/conf.d/$f" || cmp "$to/$f" "/etc/nginx/conf.d/$f"
  done
  for f in $files; do
    install -m644 "$to/$f" "/etc/nginx/conf.d/.$f.ttyt-$$"
    mv -f "/etc/nginx/conf.d/.$f.ttyt-$$" "/etc/nginx/conf.d/$f"
  done
  if ! nginx -t || ! systemctl reload nginx; then
    for f in $files; do cp -p "$from/$f" "/etc/nginx/conf.d/$f"; done
    nginx -t && systemctl reload nginx
    exit 1
  fi
  systemctl is-active nginx
)

case ${2:-all} in
  tt|yt|api|public) change_reports "$2" ;;
  edge) change_maps ;;
  reports|all)
    for part in tt yt api public; do change_reports "$part"; done
    if [ "${2:-all}" = all ]; then change_maps; fi ;;
  *) exit 2 ;;
esac
