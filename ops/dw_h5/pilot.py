"""Isolated HTTPS pilot; leave normal short-link locations untouched."""
import hashlib,os,re,sqlite3,subprocess,sys,shutil,tempfile
from pathlib import Path
from h5 import destination

root=Path('/mnt/data-disk/ai-public-links')
sys.path.insert(0,str(root/'current'))
from links import wrapper,address
home=root/'h5'
folder=home/'ops'/'pilot'
maps=Path('/etc/nginx/conf.d/01-dw-h5-routing.conf')
gy=Path('/etc/nginx/conf.d/gy.g2flow.com.conf')
rules=Path(__file__).with_name('routing.conf').read_bytes()
def put(p,data):
    tmp=p.with_name('.'+p.name+'.h5.new')
    if p.exists():shutil.copy2(p,tmp)
    tmp.write_bytes(data)
    if not p.exists():tmp.chmod(0o644)
    os.replace(tmp,p)
def check():
    subprocess.run(['nginx','-t'],check=True)
    subprocess.run(['systemctl','reload','nginx'],check=True)
def rollback():
    current=gy.read_bytes()
    block=(folder/'block').read_bytes()
    if current.count(block)!=1:raise RuntimeError('pilot block changed or removed')
    put(gy,current.replace(block,b'',1))
    remove=maps.read_bytes()==rules and not any(b'$dw_h5_path' in f.read_bytes() for f in (gy,Path('/etc/nginx/default.d/x-oauth.conf')))
    if remove:maps.unlink()
    try:check()
    except BaseException:
        if remove:put(maps,rules)
        put(gy,current)
        raise
def apply(path,slug):
    if not re.fullmatch('[a-z0-9]{10,24}',slug) or not re.fullmatch(r'/s2l/fb/[0-9]+\.html',path):raise ValueError('pilot')
    if hashlib.sha256((home/'country.conf').read_bytes()).hexdigest()!='ff8cb4e0066c4c53f951d030e2c230f2652ffbe6c10c4e1aa3e2283faaea6ee8':
        raise ValueError('geo snapshot drift')
    con=sqlite3.connect((root/'state/ids.sqlite3').as_uri()+'?mode=ro',uri=True)
    site,orig,cid,dp,digest=con.execute('select site,original,public,dp,body_sha from paths join links using(identity) where path=?',(path,)).fetchone()
    body=wrapper(address(site,cid,dp))
    if site!='2310' or orig!=cid or hashlib.sha256(body).hexdigest()!=digest or body!=(root/'public'/path[1:]).read_bytes():raise ValueError('pilot source mismatch')
    for sub,data in [('t',body),('alt/t',wrapper(destination(dp,cid)))]:
        p=home/'pilot'/sub/slug
        p.parent.mkdir(parents=True,exist_ok=True)
        put(p,data)
    initial=gy.read_bytes()
    target=b'location ~ "^/(?:s/'
    if initial.count(target)!=1 or maps.exists() or b'/t/'+slug.encode() in initial:raise RuntimeError('pilot config conflict')
    block=('''location = /t/SLUG {
    root /mnt/data-disk/ai-public-links/h5/pilot;
    default_type text/html;
    try_files $dw_h5_path$uri $uri =404;
    etag off;
    if_modified_since off;
    limit_except GET { deny all; }
    add_header Cache-Control "private, no-store" always;
    add_header Referrer-Policy "no-referrer" always;
    add_header X-Robots-Tag "noindex, nofollow" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Content-Security-Policy "default-src 'none'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'" always;
}
''').replace('SLUG',slug).encode()
    folder.mkdir(mode=0o700,exist_ok=False)
    shutil.copy2(gy,folder/'gy.before')
    (folder/'block').write_bytes(block)
    (folder/'source').write_text(str(Path(__file__).resolve()))
    if gy.read_bytes()!=initial:raise RuntimeError('concurrent edit')
    try:
        put(maps,rules)
        put(gy,initial.replace(target,block+target))
        check()
    except BaseException:
        put(gy,initial)
        if maps.exists() and maps.read_bytes()==rules:maps.unlink()
        raise
    print('pilot',slug,'original',orig,'content',dp)
if __name__=='__main__':
    if sys.argv[1:]==['rollback']:rollback()
    elif len(sys.argv)==4 and sys.argv[1]=='apply':apply(sys.argv[2],sys.argv[3])
    else:raise SystemExit('apply PATH SLUG | rollback')
