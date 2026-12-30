#!/bin/bash
# Run from a verified GitHub export. Both original and new releases remain intact.
set -euo pipefail
cd "$(dirname "$0")"
base="$(pwd -P)"
export PYTHONDONTWRITEBYTECODE=1
current=/opt/x-tag-publisher/current
prior=/mnt/data-disk/maiya-native-01a2c5c2/be5aa27263ed09abc4b56e3fa61142b0b3b21af4/x
next="$base/x"
scheduler=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
tree(){
    (cd "$1"; find . -type f \( -name '*.py' -o -name '*.js' -o -name '*.html' \) -print0 |sort -z |xargs -0 sha256sum;find . -type l -printf "%p -> %l\n" |sort)
}
swap(){
    test "$(readlink -f "$current")" = "$1"
    ln -s "$2" "$current.candidate.$$"
    mv -Tf "$current.candidate.$$" "$current"
}
restart_and_verify(){
    systemctl restart x-tag-auto.service || return 1
    local pid
    for i in {1..45};do
        pid=$(systemctl show -p MainPID --value x-tag-auto)
        if [ "$pid" != 0 ] && [ "$(readlink -f "/proc/$pid/cwd")" = "$1" ] && curl -fsS --max-time 3 http://127.0.0.1:18843/health >/dev/null 2>&1;then
            echo "x-tag-auto ready $pid"
            return 0
        fi
        sleep 1
    done
    return 1
}
case "$1" in
    stage)
        test "$(readlink -f "$current")" = "$prior"
        test ! -e "$next"
        tree "$prior" > before.sha
        cp -a "$prior" "$next"
        tree "$next" | cmp - before.sha
        python3 -B - <<'PY'
from pathlib import Path
import hashlib,json,subprocess
for name,(before,after) in json.loads(Path("files.json").read_text()).items():
    path = Path('x') / name
    def digest():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.is_file() and not path.is_symlink() and digest()==before, name
    patch=Path(path.name+'.patch').resolve()
    subprocess.run(['git','apply','--verbose',str(patch)],cwd='x',check=True)
    assert digest()==after, name
    compile(path.read_bytes(),str(path),'exec')
PY
        tree "$next" > after.sha
        ;;
    check)
        tree "$next" | cmp - after.sha
        cd "$next"
        runuser -u x-post-daily -- /usr/bin/python3 -B "$base/check.py"
        runuser -u x-post-daily -- /usr/bin/python3 -B -m unittest scripts.test_x_tag_candidate_partial scripts.test_x_tag_submissions
        ;;
    install|rollback)
        exec 8>/mnt/data-disk/maiya-x-candidates/swap.lock
        flock -n 8
        from=$prior; to=$next
        if [ "$1" = rollback ];then from=$next; to=$prior; fi
        test "$(readlink -f "$current")" = "$from"
        test "$(readlink -f /proc/$(systemctl show -p MainPID --value x-tag-auto)/cwd)" = "$from"
        tree "$prior" | cmp - before.sha
        tree "$next" | cmp - after.sha
        umask 077
        snap="$base/$1-$(date +%s)"
        mkdir -m700 "$snap"
        python3 -B "$scheduler" snapshot --lane x --output "$snap/before.json"
        # The selection HTTP service uses graceful SIGTERM and joins active handlers.
        # Never stop the native publisher or replay any candidate submission.
        swap "$from" "$to"
        result=0
        if ! restart_and_verify "$to";then
            swap "$to" "$from"
            restart_and_verify "$from"
            result=1
        fi
        python3 -B "$scheduler" restore --baseline "$snap/before.json" --wait-seconds 25 --output "$snap/after.json"
        exit "$result"
        ;;
    *) exit 2 ;;
esac
