"""Back up, stage and atomically reload only the short-url locations and the two resolver routes."""
from pathlib import Path
import os
import json
import shutil
import subprocess
import sys
from integrate import replace,once,sha

FILES={
    'gy':'/etc/nginx/conf.d/gy.g2flow.com.conf',
    'legacy':'/etc/nginx/default.d/x-oauth.conf',
    'tt':'/etc/nginx/default.d/tt-drama-code-search.conf',
    'yt':'/etc/nginx/default.d/yt-landing.conf',
}
PROXY='http://127.0.0.1:18968'
BODY=r"""
    root /mnt/data-disk/ai-public-links/public;
    default_type text/html;
    autoindex off;
    etag off;
    if_modified_since off;
    try_files $uri @public_link_miss;
    limit_except GET { deny all; }
    add_header Cache-Control "no-store" always;
    add_header Referrer-Policy "no-referrer" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Content-Security-Policy "default-src 'none'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'" always;
}
location @public_link_miss {
    internal;
    proxy_pass http://127.0.0.1:18968;
    proxy_pass_request_headers off;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_cache off;
    proxy_connect_timeout 2s;
    proxy_read_timeout 15s;
    add_header Content-Security-Policy "default-src 'none'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'" always;
}
"""
GY=r'''location ~ "^/(?:s/[1-9][0-9]*|s2l-tag/[0-9]+[.]html|s2l/[0-9]+[.]html|s2l/(?:tt|tt-auto|fb|facebook|youtube)/[1-9][0-9]{0,18}[.]html)$" {'''+BODY
LEGACY=r'''location ^~ /s2l/ {
    if ($uri !~ "^/s2l/[0-9]+[.]html$") {return 404;}'''+BODY


def transform(name,data):
    if name=='gy':
        start=data.index('    include /etc/nginx/snippets/tt-post-s2l.conf;')
        end=data.index('    location / {',start)
        return data[:start]+GY+'\n'+data[end:]
    if name=='legacy':
        start=data.index('location ^~ /s2l/ {')
        end=data.index('location = /api/x-accounts {',start)
        return data[:start]+LEGACY+'\n'+data[end:]
    start=data.index('location = /api/public/'+name+'-code/resolve {')
    end=data.index('\n}',start)
    block=once(data[start:end],'proxy_pass http://127.0.0.1:'+('8787' if name=='tt' else '18959')+';',
               'proxy_pass '+PROXY+';')
    if name=='tt':
        block=block.replace('proxy_read_timeout 10s;', 'proxy_read_timeout 12s;')
    return data[:start]+block+data[end:]


def prepare(folder):
    folder.mkdir(parents=True,exist_ok=False,mode=0o700)
    meta={}
    for tag,path in FILES.items():
        p=Path(path)
        if p.is_symlink():raise ValueError('unexpected link')
        data=p.read_bytes()
        target=transform(tag,data.decode()).encode()
        shutil.copy2(p,folder/(tag+'.old'))
        (folder/(tag+'.new')).write_bytes(target)
        meta[tag]=[sha(data),sha(target)]
    (folder/'manifest.json').write_text(json.dumps(meta))


def switch(folder,tags,rollback):
    meta=json.loads((folder/'manifest.json').read_text())
    jobs=[]
    for tag in tags:
        p=Path(FILES[tag])
        old=p.read_bytes()
        a,b=meta[tag][::-1] if rollback else meta[tag]
        target=(folder/(tag+('.old' if rollback else '.new'))).read_bytes()
        if sha(old)==b:continue
        if sha(old)!=a or sha(target)!=b:raise ValueError('drift '+tag)
        jobs.append((p,old,target))
    if not jobs:return
    history=[]
    try:
        for p,old,target in jobs:
            replace(p,target,p.stat())
            history.append((p,old))
        subprocess.run(['nginx','-t'],check=True)
        subprocess.run(['systemctl','reload','nginx'],check=True)
    except BaseException:
        for p,data in history:
            replace(p,data,p.stat())
        subprocess.run(['nginx','-t'],check=True)
        subprocess.run(['systemctl','reload','nginx'],check=True)
        raise
    print('rollback' if rollback else 'active',tags)


if __name__=='__main__':
    _,mode,location,*tags=sys.argv
    if mode=='prepare':
        prepare(Path(location))
    elif mode in ('activate','rollback'):
        switch(Path(location),tags or list(FILES),mode=='rollback')
    else:
        raise ValueError('operation')
