"""Isolated Nginx, throwaway ledger and no external navigation. Run from the staged release."""
from collections import Counter
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json, os, random, re, secrets, shutil, sqlite3, subprocess, tempfile, threading, time
from contextlib import closing
from pathlib import Path
import release, split, report

def probe(tmp):
    for file in release.EDGE:
        live=file.read_bytes()
        assert release.revert(release.transform(live))==live
    prof=Path(tmp)
    prof.chmod(0o755)
    state=prof/'local.sqlite3'
    split.init(state)
    issue=split.issue
    split.issue=lambda *a:issue(*a,state=state)
    split.active=lambda now:True
    mock=ThreadingHTTPServer(('127.0.0.1',0),split.Handler)
    threading.Thread(target=mock.serve_forever,daemon=True).start()
    with closing(sqlite3.connect(split.REG.as_uri()+'?mode=ro',uri=True)) as c:
        pages=[]
        for site in ('2310','2116','2284','2250'):
            p=c.execute("""select path from paths p join links using(identity) where site=? and not exists
            (select 1 from meta where key='mobo:'||identity) limit 1""",(site,)).fetchone()
            pages.append(p[0])
        mobo=c.execute("select path from paths p join meta m on m.key='mobo:'||p.identity limit 1").fetchone()
    other=(release.HERE/'routes.conf').read_text().replace(':18978;',':'+str(mock.server_address[1])+';')
    http="""user nginx;
daemon off;
worker_processes 1;
pid nginx.pid;
error_log error.log warn;
events { worker_connections 1024; }
http {
access_log off;
map $http_user_agent $dw_device { default other; ~*iphone ios; ~*android android; ~*windows pc; }
map "$dw_device:$http_x_lab" $dw_h5_path { default ""; ~^(pc:|ios:fixed|android:fixed) /alt; }
""" + (release.HERE/'maps.conf').read_text()+"""
server {
 listen 127.0.0.1:18979;
 location / {
    root /mnt/data-disk/ai-public-links/public;
    default_type text/html;
"""+release.INSERT.decode()+release.OLD.decode()+"""
 }
 location @public_link_miss { return 404; }
 """+other+"""
}
}"""
    conf=prof/'lab.conf'
    conf.write_text(http)
    cmd=['nginx','-p',str(prof)+'/', '-c',str(conf)]
    process=subprocess.Popen(cmd)
    try:
        time.sleep(.35)
        assert process.poll() is None
        con=HTTPConnection('127.0.0.1',18979,timeout=3)
        def fetch(path,cookie='',ua='iPhone',fixed='no'):
            con.request('GET',path,headers={'User-Agent':ua,'Cookie':cookie,'X-Lab':fixed,'X-AB-Arm':'B'})
            response=con.getresponse()
            body=response.read()
            assert response.status==200,(response.status,body[:100])
            value=(response.getheader('Set-Cookie') or '').split(';')[0]
            k='B' if b'popsreel.com' in body else 'A' if b'-vd3-' in body else 'N'
            return k,value,body
        counts=Counter();examples={}
        for _ in range(3000):
            k,cookie,b=fetch(pages[0])
            assert cookie.startswith('dwab28=')
            counts[k]+=1
            examples[k]=(cookie,b)
        assert all(86<=counts[k]<=216 for k in ['A','B']),counts
        for k,(cookie,b) in examples.items():
            assert fetch(pages[0],cookie)[2]==b
            for path in pages:
                assert fetch(path,cookie,'Android')[0]==k
            if mobo:assert fetch(mobo[0],cookie)[0]=='N'
        for k in ('A','B'):
            cookie=examples[k][0]
            for ua,fixed,want in [('iPhone','fixed','B'),('Windows','no','B'),('preview','no','N'),('curl/8 Android','no','N')]:
                kind,_,body=fetch(pages[0],cookie,ua,fixed)
                assert kind==want
                assert body==(split.ROOT/'public'/('alt' if want=='B' else '')/pages[0][1:]).read_bytes()
        st=report.ledger(int(time.time())//86400,state)
        assert len(st[0])==counts['A']+counts['B']
        split.active=lambda now:False
        assert fetch(pages[0],examples['B'][0])[0]=='N'
        mock.shutdown();mock.server_close()
        assert fetch(pages[0],examples['B'][0])[0]=='N'
        print('isolated nginx',dict(counts),'four sites, sticky return, fixed paths, Mobo, expiry and down fallback OK')
    finally:
        process.terminate()
        process.wait(timeout=6)
        if (prof/'error.log').exists():
            print('lab errors (includes deliberate fallback)',(prof/'error.log').read_text().count('[error]'))

if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=split.BASE) as tmp:probe(tmp)
