#!/usr/bin/env bash
# First installation on the existing AI CPU host. No cloud writes, no public Docker port.
set -euo pipefail
umask 077
root=/mnt/data-disk/browser-identities
app=/root/drama_material_service
web=/usr/share/nginx/html
unit=/etc/systemd/system/browser-identities.service
conf=/etc/nginx/default.d/browser-identities.conf
build="$root/client"
revision=$1
image=$2
capacity=$3
[[ "$revision" =~ ^[0-9a-f]{40}$ && "$image" =~ ^sha256:[0-9a-f]{64}$ && "$capacity" =~ ^[1-9][0-9]*$ ]]
test "$(findmnt -no UUID /mnt/data-disk)" = 3e8ac4e8-7770-456d-9e89-2ec5dd405fa8
cd "$root/repo"
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain --untracked-files=no)"
test "$(docker image inspect "$image" --format '{{.Id}}')" = "$image"
release="$root/releases/$revision"
backup="$root/backups/$revision"
assets=(browser-identities.html browser-identities.js browser-identities.css)
front=(quick-nav.js "${assets[@]}")
checkbase() {
    test "$(git hash-object "$app/app.py")" = 28104e449ed6e9b39c27ff8625d7de98af0bc3c5
    for file in "$app/static/quick-nav.js" "$web/quick-nav.js"; do
        test "$(git hash-object "$file")" = 67550c2067a60a9c0168d5a554f6fa18f617cf15
    done
}
checkbase
for file in "$unit" "$conf" "$root/current" "$root/pool.json" "$root/manager.env" "$root/state" "$backup" \
            "$release" "$app/features/browser_identities" "$web/browser-client" \
            "$app"/static/browser-identities.{html,js,css} "$web"/browser-identities.{html,js,css}; do
    if [[ -e "$file" || -L "$file" ]]; then echo "Existing path: $file"; exit 1; fi
done
echo 'Preflight OK'
mkdir -p "$release" "$backup"
git archive "$revision" features/browser_identities deploy/browser-identities app.py \
    static/quick-nav.js static/browser-identities.{js,css,html} | tar -x -C "$release"
cd "$release"
deploy=deploy/browser-identities
cmp "$build/package-lock.json" "$deploy/package-lock.json"
cmp "$build/package.json" "$deploy/package.json"
test -s "$build/public/core/rfb.js"
python3 -m py_compile app.py features/browser_identities/access.py
"$root/venv/bin/python" -B -c "from features.browser_identities import pool, server"
cp -p "$app/app.py" "$backup/app.py"
cp -p "$app/static/quick-nav.js" "$backup/app-nav.js"
cp -p "$web/quick-nav.js" "$backup/web-nav.js"
cp "$deploy"/{rollback,switch-api}.sh "$backup/"
printf '%s\n' "$revision" > "$backup/revision"
printf '{"local_capacity":%s}\n' "$capacity" > "$root/pool.json"
printf 'BROWSER_NODE_IMAGE=%s\n' "$image" > "$root/manager.env"
ln -s "$release" "$root/current"
install -m 644 "$deploy/browser-identities.service" "$unit"
systemctl daemon-reload
systemctl enable --now browser-identities.service
for _ in {1..20}; do
    code=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18995/api/browser/session || :)
    [[ "$code" == 401 ]] && break
    sleep 1
done
test "$code" = 401
echo 'Manager ready'
install -d -m 755 "$web/browser-client" "$web/browser-client/core" "$web/browser-client/docs"
install -m 644 "$build/public/core/rfb.js" "$web/browser-client/core/"
install -m 644 "$build/node_modules/@novnc/novnc/LICENSE.txt" "$web/browser-client/"
install -m 644 "$build/node_modules/@novnc/novnc/docs"/LICENSE.* "$web/browser-client/docs/"
install -m 644 "$deploy/browser-identities.conf" "$conf"
nginx -t
checkbase
install -d -m 755 "$app/features/browser_identities"
install -m 644 features/browser_identities/access.py "$app/features/browser_identities/"
publish() {
    local tmp
    tmp=$(mktemp "$2.browser.XXXXXXXX")
    install -m 644 "$1" "$tmp"
    mv -f "$tmp" "$2"
}
for f in "${front[@]}"; do
    publish "static/$f" "$app/static/$f"
    publish "static/$f" "$web/$f"
done
publish app.py "$app/app.py"
sha256sum "$app/app.py" "$app/features/browser_identities/access.py" "$conf" "$unit" \
    "$app"/static/{browser-identities.{html,js,css},quick-nav.js} \
    "$web"/{browser-identities.{html,js,css},quick-nav.js} "$web"/browser-client/{LICENSE.txt,core/rfb.js,docs/LICENSE.*} > "$backup/installed.sha256"
echo 'Scoped API switch'
bash "$backup/switch-api.sh" "$backup/switch"
echo 'API ready'
nginx -t
systemctl reload nginx
echo "Activated $revision"
