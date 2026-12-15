#!/bin/bash
# Change only the service's read-only mounts. Keep global FFmpeg and all job data intact.
set -euo pipefail
r=/data/tt-post-gpu/releases/cinema-fd4d1108
cd "$r"
exec 9>../.cinema-switch.lock
flock -w 90 9
svc=tt-gpu-direct-outro.service
tunnel=tt-gpu-direct-outro-reverse-tunnel.service
drop=/etc/systemd/system/$svc.d/95-tutorial-source-cuts.conf
target=$(readlink -f /data/tt-post-gpu/current/features/tt_gpu/worker.py)
wrapper=/data/tt-post-gpu/ffmpeg/ffmpeg
pre=5bd11451d7602b581161f479b7719839e206c3d2
post=bda16000959b474376e097befd15d3f8d7b9cf8f
oldadapter=3d3521ff6bfaac474832600bea6e9dd0ab2ec2eb
newadapter=a9f3a7acb4b03cedaaf740b75917df195509bebc
test "$(git hash-object "$wrapper")" = "$oldadapter"
test "$(git hash-object "$target")" = 66e0cb61d7a6d72a138d15e89759ee4e8748fa0a
test "$(git hash-object before.py)" = "$pre"
test "$(git hash-object before-adapter)" = "$oldadapter"
test "$(git hash-object worker.py)" = "$post"
test "$(git hash-object adapter)" = "$newadapter"
test "$(sha256sum before.conf | cut -d' ' -f1)" = 8250b92d1e3608108a00bd56e4fca4034281f4982cbd140e2737541fd3f37fee
pid=$(systemctl show -p MainPID --value "$svc")
test "$pid" -gt 0
action=$1
case "$action" in
 activate)
    cmp -s "$drop" before.conf
    sha256sum -c evidence/assets.sha256
    python3 -B - <<'PY'
import json
checks=json.load(open("rehearsal/verified.json"))
assert len(checks)==6
assert {k["sample"]:round(k["output_seconds"],1) for k in checks} == {
    "180s":197.5, "600s":597.5, "scene180":31.5,"scene600":31.5, "short":26.5, "legacy":26.5}
assert all(k["transition"] == ("code-guide-v1" if k["sample"]=="legacy" else "code-guide-cinema-v1") for k in checks)
PY
    printf '[Service]\nBindReadOnlyPaths=%s/worker.py:%s\nBindReadOnlyPaths=%s/adapter:%s\nEnvironment=TT_POST_GPU_CODE_GUIDE_DIR=%s/code_guide\n' \
       "$r" "$target" "$r" "$wrapper" "$r" > candidate.conf
    before=before.conf; after=candidate.conf
    present=$pre; wanted=$post; old=$oldadapter; new=$newadapter
    ;;
 rollback)
    cmp -s "$drop" candidate.conf
    before=candidate.conf; after=before.conf
    present=$post; wanted=$pre; old=$newadapter; new=$oldadapter
    ;;
 *) exit 2 ;;
esac
test "$(git hash-object "/proc/$pid/root$target")" = "$present"
test "$(git hash-object "/proc/$pid/root$wrapper")" = "$old"
systemctl is-active --quiet "$svc"
systemctl is-active --quiet "$tunnel"
idle() {
    test -z "$(ss -Htn state established '( sport = :8832 )')" &&
    ! lslocks --noheadings --output PATH | grep '/direct-outro-work/locks/' >/dev/null
}
for ((i=0;i<180;i++));do
    if idle;then break;fi
    sleep 1
done
idle
cmp -s "$drop" "$before"
recover() {
    trap - ERR
    set +e
    install -m644 "$before" "$drop"
    systemctl daemon-reload
    if [[ "$(systemctl show -p MainPID --value "$svc")" != "$pid" ]]; then
        systemctl restart "$svc"
    fi
    systemctl start "$tunnel"
    exit 1
}
trap recover ERR
install -m644 "$after" "$drop"
systemctl daemon-reload
idle
systemctl try-restart "$svc"
for ((i=0;i<45;i++));do
    if curl -fsS --max-time 2 http://127.0.0.1:8832/health -o "evidence/health-$action.json" 2>/dev/null; then break;fi
    sleep .5
done
curl -fsS --max-time 5 http://127.0.0.1:8832/health |python3 -c 'import json,sys;h=json.load(sys.stdin);assert h["status"]=="ok" and h["media_mode"]=="direct_outro" and h["profile"]=="tt-post-direct-outro-hevc-720x1280-v2" and h["asset_identity_ready"]'
active=$(systemctl show -p MainPID --value "$svc")
test "$active" -gt 0
test "$active" != "$pid"
test "$(git hash-object "/proc/$active/root$target")" = "$wanted"
test "$(git hash-object "/proc/$active/root$wrapper")" = "$new"
test "$(git hash-object "$wrapper")" = "$oldadapter"
if [[ $action == activate ]];then
    grep -Fq "TT_POST_GPU_CODE_GUIDE_DIR=$r/code_guide" "$drop"
fi
systemctl start "$tunnel"
systemctl is-active --quiet "$svc"
systemctl is-active --quiet "$tunnel"
trap - ERR
echo "Direct-outro $action verified, PID $active"
