"""Install only the independent FB ads services. Keep all ledgers on rollback."""
import json
from contextlib import closing
from pathlib import Path
import os
import shutil
import sqlite3
import subprocess as sp
import sys
import time
from install import run,output,copy_file,HTML,APP,UNITS,NAV,SRC

ROOT=Path('/mnt/data-disk/comment-watch')
DATA=ROOT/'fb-ads'
LIVE=Path('/opt/fb-ad-comments/current')
NG=Path('/etc/nginx/default.d/fb-ad-comments.conf')
ITEM=dict(key='fbAdComments',label='FB 投放评论巡检',description='查看广告帖外链、隐藏记录与恢复结果',
          kind='page',href='/fb-ad-comments.html',module='social_analytics',enabled=True,order=19)
SERVICES=['fb-ad-comments-'+x+'.service' for x in ('source','web','worker')]


def files():
    for name in ('fb-ad-comments.html','fb-ad-comments.css','fb-ad-comments.js'):
        for root in (HTML,APP/'static'):
            yield root/name,(SRC/name).read_bytes()
    for lane,unit in zip(('source','web','worker'),SERVICES):
        identity='comment-watch' if lane=='web' else 'root'
        conf=(SRC/'service.in').read_text().replace('@LANE@','FB ad '+lane).replace(
            '@USER@',identity).replace('@EXEC@','ads_'+lane+'.py').replace('/opt/comment-watch/current',str(LIVE))
        env='Environment=WATCH_ROOT='+str(DATA)+'\n'
        if lane=='web':
            env+='ProtectHome=yes\nReadOnlyPaths='+str(ROOT)+'\nReadWritePaths='+str(DATA/'policy')
        else:
            env+='EnvironmentFile=/etc/fb-auto-post.env'
        yield UNITS/unit,conf.replace('@ENV@',env).encode()
    yield NG,(SRC/NG.name).read_bytes()


def nav(add):
    orig=NAV.read_bytes()
    groups=json.loads(orig.decode('utf-8-sig'))
    items=next(g['items'] for g in groups if g['key']=='social_reports')
    present=[r for g in groups for r in g['items'] if r['key']==ITEM['key']]
    if add:
        if present:raise RuntimeError('navigation conflict')
        items.append(ITEM)
    else:
        if not present:return
        if ITEM not in items:raise RuntimeError('navigation changed')
        items.remove(ITEM)
    if orig!=NAV.read_bytes():raise RuntimeError('concurrent navigation edit')
    copy_file(NAV,(json.dumps(groups,ensure_ascii=False,indent=2)+'\n').encode(),NAV.stat().st_mode&0o777)


def rollback(bak):
    if (bak/'version').read_text()!=SRC.name or LIVE.resolve()!=SRC:raise RuntimeError('release changed')
    for path,content in files():
        if path.exists() and path.read_bytes()!=content:raise RuntimeError('later edit: '+str(path))
    nav(False)
    for unit in reversed(SERVICES):
        if (UNITS/unit).exists():run('systemctl','disable','--now',unit)
    for path,content in files():
        if path.exists() and path.read_bytes()==content:path.unlink()
    LIVE.unlink()
    run('systemctl','daemon-reload')
    run('nginx','-t')
    run('systemctl','reload','nginx')


def install():
    if LIVE.exists() or LIVE.is_symlink() or any(p.exists() for p,_ in files()):raise RuntimeError('already installed')
    if DATA.resolve()!=DATA or (DATA/'policy/rules.json').resolve()!=ROOT/'policy/rules.json':
        raise RuntimeError('check storage')
    bak=ROOT/'backup'/('fb-ads-'+str(int(time.time())))
    bak.mkdir(mode=0o700)
    (bak/'version').write_text(SRC.name)
    shutil.copy2(NAV,bak/NAV.name)
    shutil.copy2(ROOT/'policy/rules.json',bak/'rules.json')
    with closing(sqlite3.connect('file:'+str(DATA/'fb/events.sqlite3')+'?mode=ro',uri=True)) as c,closing(sqlite3.connect(str(bak/'ads.sqlite3'))) as b:
        c.backup(b,pages=2048,sleep=.05)
        if b.execute('pragma quick_check').fetchone()[0]!='ok':raise RuntimeError('backup failed')
    print('backup',bak,flush=True)
    LIVE.parent.mkdir(exist_ok=True)
    LIVE.symlink_to(SRC)
    try:
        for p,content in files():
            if p.exists():raise RuntimeError('concurrent change: '+str(p))
            copy_file(p,content)
        run('systemctl','daemon-reload')
        run('nginx','-t')
        for unit in SERVICES:run('systemd-analyze','verify',str(UNITS/unit))
        if output('systemctl','show','fb-ad-watch-staging.service','-p','ActiveState','--value')=='active':
            run('systemctl','stop','fb-ad-watch-staging.service')
        run('systemctl','enable','--now',*SERVICES[:2])
        for _ in range(45):
            if sp.run(['curl','-s','-o','/dev/null','-w','%{http_code}','http://127.0.0.1:18998/api/fb-ad-comments/status'],
                      capture_output=True).stdout==b'401':break
            time.sleep(.4)
        else:raise RuntimeError('authentication check failed')
        run('systemctl','reload','nginx')
        nav(True)
        run('systemctl','enable','--now',SERVICES[2])
        time.sleep(4)
        for s in SERVICES:
            run('systemctl','is-active',s)
            pid=output('systemctl','show',s,'-p','MainPID','--value')
            if Path('/proc',pid,'cwd').resolve()!=SRC:raise RuntimeError('wrong working directory')
        print('active',SRC,flush=True)
    except Exception:
        rollback(bak)
        raise


if __name__=='__main__':
    if sys.argv[1:]==['install']:install()
    elif len(sys.argv)==3 and sys.argv[1]=='rollback':rollback(Path(sys.argv[2]))
    else:raise ValueError('install or rollback BACKUP')
