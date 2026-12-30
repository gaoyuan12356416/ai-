#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
b="$PWD"
sha=$(cat VERSION)
native=/mnt/data-disk/maiya-native-01a2c5c2/$sha
export PYTHONDONTWRITEBYTECODE=1
x=/opt/x-tag-publisher/current
fb=/opt/fb-auto-post/current
m=/opt/maiya-templates/current
unit=/etc/systemd/system/maiya-templates.service
swap(){
  local current=$1 expected=$2 next=$3
  if [ "$(readlink -f "$current")" = "$next" ]; then return; fi
  test "$(readlink -f "$current")" = "$expected"
  test -d "$next"
  ln -s "$next" "$current.maiya.$$"
  mv -Tf "$current.maiya.$$" "$current"
}
health(){
  for i in {1..60}; do
    if systemctl is-active --quiet "$1" && curl -fsS --max-time 3 "http://127.0.0.1:$2/$3" >/dev/null 2>&1;then
      echo "$1 healthy";return 0
    fi
    sleep 1
  done
  return 1
}
check_root(){
  local pid
  pid=$(systemctl show "$1" -p MainPID --value)
  test "$pid" != 0
  test "$(readlink -f "/proc/$pid/cwd")" = "$(readlink -f "$2")"
}
tree(){
  (cd "$1";find . -type f \( -name '*.py' -o -name '*.js' -o -name '*.html' \) -print0|sort -z|xargs -0 sha256sum;find . -type l -printf "%p -> %l\n"|sort)
}
case "$1" in
  prepare)
    test ! -e "$native"
    install -d -m 755 /mnt/data-disk/maiya-native-01a2c5c2 "$native"
    for n in x fb; do
      if [ "$n" = x ];then app=$x;else app=$fb;fi
      old=$(readlink -f "$app")
      echo "$old" > "prior-$n"
      tree "$old" > "prior-$n.sha"
      cp -a "$old" "$native/$n"
      tree "$native/$n" | cmp - "prior-$n.sha"
    done
    python3 -B stage.py stage "$native/x" "$native/fb" /root/drama_material_service /usr/share/nginx/html "$native/x"
    python3 -B stage.py install x pub f
    for n in x fb;do
      tree "$native/$n" > "next-$n.sha"
      printf '%s\n' "$sha" > "$native/$n/MAIYA_VERSION"
      chmod 644 "$native/$n/MAIYA_VERSION"
    done
    python3 -B - <<'PY'
from contextlib import closing
import sqlite3,json
from pathlib import Path
for path,table,name in [('/root/drama_material_service/data/drama_material_jobs.sqlite3','youtube_channel_template','youtube'),
   ('/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3','fb_auto_template','fb'),
   ('/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3','x_auto_template','x')]:
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as db:
        db.row_factory=sqlite3.Row
        rows=[dict(r) for r in db.execute('SELECT * FROM '+table)]
        Path(name+'-templates.before').write_text(json.dumps(rows,ensure_ascii=False))
        print(name,'templates',len(rows))
        if name!='youtube':
            count=db.execute('SELECT count(*) FROM '+table+'_version WHERE config_json LIKE ?',('%麦芽社媒素材%',)).fetchone()[0]
            assert count==0,'Existing NetShort template found'
PY
    ;;
  worker)
    test ! -e "$m";test ! -e "$unit"
    install -d /opt/maiya-templates
    ln -s "$b" "$m"
    install -m644 maiya-templates.service "$unit"
    systemctl daemon-reload
    systemctl enable --now maiya-templates.service
    for i in {1..40};do if test -S /run/maiya-templates/api.sock;then break;fi;sleep 1;done
    test -S /run/maiya-templates/api.sock
    check_root maiya-templates "$m"
    ;;
  fb|x|yt|site)
    action=install
    if [ "$#" -ge 2 ] && [ "$2" = rollback ];then action=rollback;fi
    case "$1" in
      x|fb)
        if [ "$1" = x ];then app=$x;else app=$fb;fi
        old=$(cat "prior-$1")
        next="$native/$1"
        tree "$next" | cmp - "next-$1.sha"
        tree "$old" | cmp - "prior-$1.sha"
        if [ "$action" = rollback ];then swap "$app" "$next" "$old";else swap "$app" "$old" "$next";fi
        if [ "$1" = x ];then
          systemctl restart x-tag-post
          health x-tag-post 8821 health
          check_root x-tag-post "$x"
          systemctl restart x-tag-auto
          health x-tag-auto 18843 health
          check_root x-tag-auto "$x"
        else
          python3 -B guard_fb.py
          health fb-auto-post-service 18835 health
          check_root fb-auto-post-service "$fb"
        fi
        ;;
      yt)
        python3 -B stage.py "$action" yt
        systemctl restart drama-material-api
        health drama-material-api 8787 api/ui/topbar
        systemctl restart youtube-auto-publish-worker
        systemctl is-active youtube-auto-publish-worker
        ;;
      site)
        python3 -B stage.py "$action" site
        ;;
    esac
    ;;
  rollback)
    bash switch.sh site rollback
    bash switch.sh yt rollback
    bash switch.sh fb rollback
    bash switch.sh x rollback
    test "$(readlink -f "$m")" = "$b"
    cmp "$unit" maiya-templates.service
    systemctl disable --now maiya-templates
    unlink "$unit";unlink "$m"
    systemctl daemon-reload
    ;;
  *) exit 2;;
esac
