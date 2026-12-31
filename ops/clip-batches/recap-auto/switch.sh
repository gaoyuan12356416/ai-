#!/bin/bash
set -euo pipefail
umask 077
R=/mnt/data-disk/clip-batches
B=$(cd "$(dirname "$0")" && pwd -P)
base=$(cat "$B/base")
sha=$(cat "$B/commit")
[[ "$sha" =~ ^[a-f0-9]{40}$ && "$base" =~ ^[a-f0-9]{40}$ ]]
app=/opt/clip-batches/current
old="$R/releases/$base"
new="$R/releases/$sha"
D="$R/state/batches.sqlite3"
pages=(clip-batches.js clip-batches.html)
roots=(/usr/share/nginx/html /root/drama_material_service/static)
modules=(ai_video_editing/composition.py clip_batches/recap.py clip_batches/recap_board.py clip_batches/recap_voice.py clip_batches/sources.py clip_batches/store.py)
cd "$R/source"
mode=${1:?deploy or rollback}
exec 9>"$B/switch.lock"
flock -n 9
case "$mode" in
 deploy) from=$old; to=$new; pre=old; post=new; op=upgrade ;;
 rollback) from=$new; to=$old; pre=new; post=old; op=revert ;;
 *) exit 2 ;;
esac
exec >>"$B/$mode.log" 2>&1
date -Is
check_current() {
 test "$(readlink -f "$app")" = "$from"
 for d in "$to" "$from"; do test "$(cat "$d/VERSION")" = "$(basename "$d")"; done
 for f in "${pages[@]}";do
  for root in "${roots[@]}";do cmp "$B/$pre-$f" "$root/$f"; done
 done
}
health() {
 curl -fsS --max-time 5 http://127.0.0.1:18973/local-health | grep -F "$(basename "$1")" |grep -E '"ready": *true'
}
check_current
(cd "$B";sha256sum -c --quiet assets.sha256)
(cd "$old";sha256sum -c --quiet "$B/previous.sha256")
(cd "$new";sha256sum -c --quiet "$B/current.sha256")
if [ "$mode" = deploy ];then
 test "$(git rev-parse "$sha^{commit}")" = "$sha"
 grep -q '^ISOLATED-OK' "$B/isolated.log"
 grep -q '^OK' "$B/test.log"
 for f in "${modules[@]}";do git show "$sha:features/$f" | cmp - "$new/$f"; done
 for f in "${pages[@]}";do git show "$sha:static/$f" | cmp - "$B/new-$f"; done
 git show "$sha:ops/clip-batches/recap-auto/templates.py" |cmp - "$B/templates.py"
 test ! -e "$B/changes.json"
else
 python3 -B "$B/templates.py" check "$D" "$B/changes.json"
fi
test "$(systemctl show clip-batches -p KillMode --value)" = mixed
test "$(systemctl show clip-batches -p TimeoutStopUSec --value)" = infinity
pid=$(systemctl show clip-batches -p MainPID --value)
test "$(readlink -f /proc/$pid/cwd)" = "$from"
health "$from"
systemctl show clip-batches ai-video-editing clip-review-notice drama-material-api -p Id,ActiveState,MainPID,NRestarts > "$B/$mode-before.txt"
python3 -B - "$D" "$B" "$mode" <<'PY'
import sys,sqlite3,time
from pathlib import Path
db,b,mode=sys.argv[1:]
snap=Path(b)/(mode+'-'+str(time.time_ns())+'.sqlite3')
src=sqlite3.connect('file:'+db+'?mode=ro',uri=True,timeout=20)
dst=sqlite3.connect(snap)
src.backup(dst,pages=512)
assert dst.execute("pragma quick_check").fetchone()[0]=='ok'
print('backup',snap,flush=True)
print('before',[(t,dst.execute('select count(*) from '+t).fetchone()[0]) for t in ('templates','batches','targets','outputs','ai_youtube_final_material','recut_delivery')],"in progress",dst.execute('select count(*) from targets where done=0').fetchone()[0],flush=True)
(Path(b)/(mode+'-snapshot')).write_text(str(snap))
PY
check_current
echo "Graceful drain of clip-batches $pid"
date -Is
ln -s "$to" "$app.$.next"
if [ "$mode" = rollback ];then
 python3 -B "$B/templates.py" "$op" "$D" "$B/changes.json"
fi
mv -Tf "$app.$.next" "$app"
# The unit joins its active steps and keeps serving reads while it drains.
systemctl restart clip-batches.service
for i in {1..40};do if health "$to" 2>/dev/null;then break;fi; sleep 1;done
now=$(systemctl show clip-batches -p MainPID --value)
test "$now" != "$pid"; test "$(readlink -f /proc/$now/cwd)" = "$to"
health "$to"
echo "clip-batches $pid -> $now"
if [ "$mode" = deploy ];then
 python3 -B "$B/templates.py" "$op" "$D" "$B/changes.json"
fi
for f in "${pages[@]}";do
 for root in "${roots[@]}";do
  cmp "$B/$pre-$f" "$root/$f"
  install -m 644 "$B/$post-$f" "$root/.$f.$$.tmp"
  mv -Tf "$root/.$f.$$.tmp" "$root/$f"
  cmp "$B/$post-$f" "$root/$f"
 done
done
systemctl show clip-batches ai-video-editing clip-review-notice drama-material-api -p Id,ActiveState,MainPID,NRestarts > "$B/$mode-after.txt"
health "$to";date -Is;echo "DONE $mode"
