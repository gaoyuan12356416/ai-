#!/bin/bash
# Only the private guide service sees the replacement worker. Nothing writes to job storage.
set -eu -o pipefail
action=$1
sha=$2
[[ $sha =~ ^[0-9a-f]{40}$ ]]
base=/data/tt-post-gpu
dir=$(dirname "$(dirname "$(dirname "$(dirname "$(readlink -f "$0")")")")")
test "$dir" = "$base/releases/guide-music-1221-$(printf %.10s "$sha")"
cd "$dir"
test "$(cat github-commit)" = "$sha"
test "$(git get-tar-commit-id < node.tar)" = "$sha"
(cd source; tar -df ../node.tar)
exec 9>../.cinema-switch.lock
flock -w 90 9
svc=tt-gpu-direct-outro.service
tunnel=tt-gpu-direct-outro-reverse-tunnel.service
drop=/etc/systemd/system/$svc.d/95-tutorial-source-cuts.conf
target=$(readlink -f "$base/current/features/tt_gpu/worker.py")
wrapper=$base/ffmpeg/ffmpeg
old=$base/releases/guide-audio-1217-8237302d88
script=$dir/source/ops/tt-guide-music-1221/check.py
pid() { systemctl show -p MainPID --value "$svc"; }
digest() { sha256sum "$1" | cut -d' ' -f1; }
active=$(pid)
test "$active" -gt 1
before=4175c1b5b6717dd9eee2b0ae50071b151017284b870552b73b2e8e40f8064665
after=$(digest source/features/tt_gpu/worker.py)
initial=df00614486c5449f194c673f07412e06e3e6cc9f96d8477873fe2705e9e1e5b5
check_live() {
    local n
    n=$(pid)
    test "$n" -gt 1
    test "$(digest "/proc/$n/root$target")" = "$1"
    test "$(digest "/proc/$n/root$wrapper")" = 186770fb8ddd420473f81bc0b3ac23493d61aeea4b527f5647a459e95eb71d29
    systemctl is-active --quiet "$svc"
}
health() {
    curl -fsS --max-time 6 http://127.0.0.1:8832/health | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d["status"]=="ok" and d["media_mode"]=="direct_outro" and d["asset_identity_ready"]'
}
idle() {
    test -z "$(ss -Htn state established '( sport = :8832 )')" &&
        ! lslocks --noheadings --output PATH | grep '/direct-outro-work/locks/' >/dev/null
}
test "$(digest "$old/worker.py")" = "$before"
test "$(digest "$old/candidate.conf")" = "$initial"
systemctl is-active --quiet "$tunnel"
case "$action" in
    check)
        check_live "$before"
        cmp -s "$drop" "$old/candidate.conf"
        health
        "$base/runtime/bin/python" -B "$script" staged | tee smoke-staged.log
        printf '%s\n' "$after" > checked
        exit 0 ;;
    install)
        check_live "$before"
        test "$(cat checked)" = "$after"
        cmp -s "$drop" "$old/candidate.conf"
        test ! -L backup
        mkdir -p -m700 backup
        if ! test -f backup/before.conf; then
            cp -p "$drop" backup/before.conf
            cp -p "/proc/$active/root$target" backup/worker.py
        fi
        install -m444 source/features/tt_gpu/worker.py worker.py
        sed "s|=$old/worker.py:|=$dir/worker.py:|" backup/before.conf > candidate.conf
        grep -Fqx "BindReadOnlyPaths=$dir/worker.py:$target" candidate.conf
        from=backup/before.conf; to=candidate.conf; wanted=$after ;;
    rollback)
        check_live "$after"
        from=candidate.conf; to=backup/before.conf; wanted=$before ;;
    *) exit 2 ;;
esac
test "$(digest backup/before.conf)" = "$initial"
test "$(digest backup/worker.py)" = "$before"
test "$(digest worker.py)" = "$after"
cmp -s "$drop" "$from"
health
for ((i=0;i<240;i++)); do
    if idle; then break; fi
    sleep 2
done
idle
cmp -s "$drop" "$from"
test "$(pid)" = "$active"
recover() {
    trap - ERR
    set +e
    if cmp -s "$drop" "$to"; then
        install -m644 "$from" "$drop"
        systemctl daemon-reload
        if [[ $(pid) != "$active" ]] && idle; then systemctl restart "$svc"; fi
        systemctl start "$tunnel"
    fi
    exit 1
}
trap recover ERR
install -m644 "$to" "$drop"
systemctl daemon-reload
idle
systemctl try-restart "$svc"
for ((i=0;i<60;i++)); do
    if health >/dev/null 2>&1;then break;fi
    sleep .5
done
health
test "$(pid)" != "$active"
check_live "$wanted"
systemctl start "$tunnel"
systemctl is-active --quiet "$tunnel"
if [[ "$action" == install ]]; then
    "$base/runtime/bin/python" -B "$script" active | tee smoke-live.log
fi
trap - ERR
echo "$action verified, PID $active -> $(pid), worker $wanted"
