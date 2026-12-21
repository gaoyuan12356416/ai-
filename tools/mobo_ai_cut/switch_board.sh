#!/bin/bash
# Run from an extracted tools/mobo_ai_cut Git tree, with its full commit as directory name.
set -euo pipefail
umask 077
root=/mnt/data-disk/mobo-ai-cut
base=23f7ebd4cad73a23146c1df2bc1692191cbee0b4
live=/opt/mobo-ai-cut
new=$(dirname "$(readlink -f "$0")")
sha=${new##*/}
old="$root/releases/$base"
backup="$root/backups/20261221-board-${sha:0:8}"
test "$(findmnt -nro UUID /mnt/data-disk)" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
[[ $sha =~ ^[0-9a-f]{40}$ && $new == "$root/releases/$sha" ]]
verify_tree() {
    local version=$1
    local folder="$root/releases/$version"
    git --git-dir="$root/upstream.git" ls-tree "$version:tools/mobo_ai_cut" |
        while read -r mode type hash name; do
            [[ $type == blob && $(git hash-object "$folder/$name") == "$hash" ]] || {
                echo "changed file $name" >&2; exit 1;
            }
        done
}
status() {
    systemctl show mobo-ai-cut.service mobo-ai-cut.timer mobo-hit@x.timer mobo-hit@fb.timer mobo-delivery.timer \
        -p Id -p ActiveState -p MainPID -p Result -p NextElapseUSecRealtime
    readlink -f "$live/current" "$live/publisher"
}
switch() {
    local name=$1 from=$2 to=$3 path="$live/$1"
    if [[ $(readlink -f "$path") == "$to" ]]; then return; fi
    [[ -L $path && $(readlink -f "$path") == "$from" ]]
    ln -s "$to" "$path.board.$$"
    mv -Tf "$path.board.$$" "$path"
    test "$(readlink -f "$path")" = "$to"
}
case "$1" in
    check|activate)
        verify_tree "$base"
        verify_tree "$sha"
        test "$(readlink -f "$live/current")" = "$old"
        test "$(readlink -f "$live/publisher")" = "$old"
        if [[ $1 == check ]]; then status; exit; fi
        mkdir -m 700 "$backup"
        status > "$backup/before.status"
        tar -C "$root/releases" --exclude=__pycache__ -czf "$backup/release.tar.gz" "$base"
        tar -C "$root/releases" -dzf "$backup/release.tar.gz"
        sha256sum "$backup/release.tar.gz" > "$backup/sha256"
        switch publisher "$old" "$new"
        switch current "$old" "$new"
        status | tee "$backup/after.status"
        ;;
    rollback)
        sha256sum -c "$backup/sha256"
        verify_tree "$base"
        # Before the first ranked batch, restore both pointers. After that,
        # preserve receipt compatibility and roll back selection between days.
        switch current "$new" "$old"
        if ! grep -q '"board_day"' "$root"/days/20??????/meta.json; then
            switch publisher "$new" "$old"
        fi
        status
        ;;
    *) exit 2;;
esac
