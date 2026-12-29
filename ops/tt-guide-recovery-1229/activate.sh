#!/bin/bash
# Install the same reviewed adapter for the live directory and the next service mount.
# Each new encoding subprocess opens the executable by path. No worker is stopped.
set -euo pipefail
umask 077
base=/data/tt-post-gpu
cd "$(dirname "$0")/../.."
rel=$PWD
svc=tt-gpu-direct-outro.service
drop=/etc/systemd/system/$svc.d/95-tutorial-source-cuts.conf
ff=$base/ffmpeg/ffmpeg
guide=$base/releases/cinema-fd4d1108/adapter
worker=$(readlink -f "$base/current/features/tt_gpu/worker.py")
verify=$rel/ops/tt-guide-recovery-1229/verify.py
src=$rel/ops/gpu-service-migration-20260828/tt/ffmpeg_adapter.py
py=$base/runtime/bin/python
exec 9<>"$base/ffmpeg/.adapter-update.lock"
flock -x 9
pid=$(systemctl show -p MainPID --value "$svc")
test "$pid" -gt 1
check() { echo "$1  $2" | sha256sum -c -; }
atomic() {
    install -m "$3" "$1" "$2.next-$$"
    mv -fT "$2.next-$$" "$2"
}
case "${1:-}" in
    stage)
        check 3e2f522f3b7a4851ef0d3c536f45fb8773e5aea112ef753813dc02d8e2da3fb4 "$ff"
        check 361a75e6168e9a7e7edef058c3b7025f4bb067f7d77e366444cca51173ae5483 "$drop"
        check 186770fb8ddd420473f81bc0b3ac23493d61aeea4b527f5647a459e95eb71d29 "$guide"
        check db2ce70f458faf62f068b638e8e619a397cb4a6546f2c38d10da962bb6b91d30 "/proc/$pid/root$worker"
        check c34815e5271aecd549e2334a659eebee62de5c86f763d1f15026b11582f1184d "$ff.bin"
        cmp "$ff" "/proc/$pid/root$ff"
        mkdir backup
        cp -p "$ff" backup/ffmpeg
        cp -p "$drop" backup/95.conf
        cp -p "$guide" backup/guide
        systemctl show "$svc" tt-gpu-publisher.service -p Id -p MainPID -p ActiveState >backup/services
        sha256sum backup/* >before.sha256
        install -m 555 "$src" adapter
        sed "s|^BindReadOnlyPaths=$guide:|BindReadOnlyPaths=$rel/adapter:|" "$drop" >next.conf
        grep -Fxq "BindReadOnlyPaths=$rel/adapter:$ff" next.conf
        sha256sum adapter next.conf "$verify" "$rel/ops/tt-guide-recovery-1229/activate.sh" >release.sha256
        # Private scratch mounts only. The actual service namespace is never modified.
        unshare --mount --propagation private bash -ceu '
            mount --bind "$1" "$2"
            mount --bind "$3" "$4"
            exec "$5" -B "$6" render
        ' _ "$base/releases/guide-music-1221-7f1beea896/worker.py" "$worker" "$rel/adapter" "$ff" "$py" "$verify"
        touch verified
        ;;
    install)
        test -f verified
        sha256sum -c before.sha256
        sha256sum -c release.sha256
        cmp "$drop" backup/95.conf
        cmp "$ff" backup/ffmpeg
        cmp "$ff" "/proc/$pid/root$ff"
        check db2ce70f458faf62f068b638e8e619a397cb4a6546f2c38d10da962bb6b91d30 "/proc/$pid/root$worker"
        atomic next.conf "$drop" 644
        systemctl daemon-reload
        atomic adapter "$ff" 755
        test "$(systemctl show -p MainPID --value "$svc")" = "$pid"
        cmp adapter "/proc/$pid/root$ff"
        nsenter -t "$pid" -m -- "$py" -B "$verify" check
        systemctl is-active "$svc" tt-gpu-direct-outro-reverse-tunnel.service tt-gpu-publisher.service
        systemctl show "$svc" tt-gpu-publisher.service -p Id -p MainPID -p ActiveState >after-services
        diff -u backup/services after-services
        date -Is >installed
        ;;
    rollback)
        # Use the last working guide-aware adapter. The exact failed snapshot is retained for audit.
        sha256sum -c before.sha256
        cmp "$drop" next.conf
        cmp "$ff" adapter || cmp "$ff" backup/ffmpeg
        cmp "$ff" "/proc/$pid/root$ff"
        atomic backup/95.conf "$drop" 644
        systemctl daemon-reload
        atomic backup/guide "$ff" 755
        cmp backup/guide "/proc/$pid/root$ff"
        nsenter -t "$pid" -m -- "$py" -B "$verify" check
        ;;
    *) echo "stage | install | rollback" >&2; exit 2 ;;
esac
