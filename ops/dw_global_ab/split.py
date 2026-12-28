"""Isolated loopback handler for the two 5% cohorts. No IP, UA or account data stored."""
import hashlib, html, json, os, re, secrets, sqlite3, sys, time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, urlencode

BASE = Path('/mnt/data-disk/dw-global-ab-20261228')
ROOT = Path('/mnt/data-disk/ai-public-links')
REG = ROOT/'state/ids.sqlite3'
STATE = BASE/'state/ab.sqlite3'
SLOT = BASE/'window.json'
STOP = BASE/'stop'
PAT = re.compile(r'/(?:s/[1-9][0-9]*|s2l-tag/\d+\.html|s2l/\d+\.html|s2l/(?:tt|tt-auto|fb|facebook|youtube)/[1-9][0-9]{0,18}\.html)')
SCHEMA = """
CREATE TABLE IF NOT EXISTS visits(visitor TEXT PRIMARY KEY, arm TEXT NOT NULL, at INTEGER NOT NULL,
 device TEXT NOT NULL, site TEXT NOT NULL, hits INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS links(alias TEXT PRIMARY KEY, visitor TEXT NOT NULL REFERENCES visits(visitor),
 public TEXT NOT NULL, site TEXT NOT NULL, at INTEGER NOT NULL, hits INTEGER NOT NULL DEFAULT 0,
 UNIQUE(visitor,public));
CREATE INDEX IF NOT EXISTS ab_at ON links(at);
CREATE TABLE IF NOT EXISTS hits(day INTEGER NOT NULL, arm TEXT NOT NULL, n INTEGER NOT NULL,
 PRIMARY KEY(day,arm));
"""
def init(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
        db.commit()

def source(path, root, reg):
    if not PAT.fullmatch(path): return
    with closing(sqlite3.connect(reg.as_uri()+'?mode=ro',uri=True,timeout=.15)) as c:
        row=c.execute("""select site,public,dp,body_sha from paths p join links l using(identity)
        where path=? and not exists(select 1 from meta where key='mobo:'||l.identity)""",(path,)).fetchone()
    if not row: return
    site,public,dp,digest=row
    if site not in ('2116','2250','2284','2310'):return
    b=(root/'public'/path[1:]).read_bytes()
    if hashlib.sha256(b).hexdigest()!=digest:return
    return site,public,dp,b

def render(source,arm,alias,root,path):
    site,public,dp,b=source
    if arm=='B': b=(root/'public'/'alt'/path[1:]).read_bytes()
    raw=b.decode('utf8')
    tag=re.search(r'<link rel="canonical" href="([^"]+)"',raw)
    if not tag or raw.count(tag[1])!=3:raise ValueError('wrapper')
    url=html.unescape(tag[1])
    u=urlsplit(url)
    args=parse_qs(u.query,keep_blank_values=True)
    if u.scheme!='https' or u.fragment or args.get('af_c_id')!=[public]:raise ValueError('origin')
    if arm=='A':
        if u.netloc!='www.dramawavew2a.com' or u.path!='/ads/101/'+site+'/view' or args!={'af_c_id':[public],'af_dp':[dp]}:
            raise ValueError('app path')
        dst=url+'&af_adset='+alias
    else:
        if u.netloc!='popsreel.com' or u.path!='/series/'+dp+'/1' or args.get('c')!=['gyshemei'] or set(args)!={'pixel_id','c','af_c_id'}:
            raise ValueError('web path')
        args['af_c_id']=[alias]
        dst=u._replace(query=urlencode(args,doseq=True)).geturl()
    return raw.replace(tag[1],html.escape(dst,quote=True)).encode()

def active(now):
    if STOP.exists() or not SLOT.is_file():return False
    w=json.loads(SLOT.read_text())
    return w['start']<=now<w['end']==w['start']+604800

def issue(arm,token,device,path,now,state=STATE,root=ROOT,reg=REG):
    if (arm not in ('A','B') or device not in ('ios','android')
        or not re.fullmatch('[0-9a-f]{32}',token)):return
    src=source(path,root,reg)
    if not src:return
    site,public,dp,_=src
    visitor=hashlib.sha256(('dw28/'+token).encode()).hexdigest()[:32]
    with closing(sqlite3.connect(state.as_uri()+'?mode=rw',uri=True,timeout=.25)) as c, c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('INSERT OR IGNORE INTO visits(visitor,arm,at,device,site) VALUES(?,?,?,?,?)',
                  (visitor,arm,now,device,site))
        if c.execute('SELECT arm FROM visits WHERE visitor=?',(visitor,)).fetchone()[0]!=arm:
            raise ValueError('arm mismatch')
        old=c.execute('SELECT alias FROM links WHERE visitor=? and public=?',(visitor,public)).fetchone()
        alias=old[0] if old else ('-vd3-'+secrets.token_hex(12) if arm=='A' else secrets.token_hex(16))
        if not old:
            if arm=='B':
                with closing(sqlite3.connect(reg.as_uri()+'?mode=ro',uri=True,timeout=.15)) as r:
                    if r.execute('select 1 from links where alias=? or public=?',(alias,alias)).fetchone():
                        raise ValueError('duplicate id')
            c.execute('INSERT INTO links(alias,visitor,public,site,at) VALUES(?,?,?,?,?)',
                      (alias,visitor,public,site,now))
        doc=render(src,arm,alias,root,path)
        c.execute('UPDATE visits SET hits=hits+1 WHERE visitor=?',(visitor,))
        c.execute('UPDATE links SET hits=hits+1 WHERE alias=?',(alias,))
        c.execute('INSERT INTO hits VALUES(?,?,1) ON CONFLICT(day,arm) DO UPDATE SET n=n+1',(now//86400,arm))
        return doc

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def do_GET(self):
        if self.path=='/health':
            try:
                with closing(sqlite3.connect(STATE.as_uri()+'?mode=ro',uri=True)) as c:
                    c.execute('SELECT 1 FROM visits limit 1').fetchone()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'OK')
            except Exception:self.send_error(503)
            return
        doc=None
        try:
            now=int(time.time())
            if active(now):
                doc=issue(*(self.headers.get('X-AB-'+k,'') for k in ('Arm','Token','Device','Path')),now)
        except Exception as e:
            print('fallback',type(e).__name__,flush=True)
        if not doc:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(doc)))
        self.end_headers()
        self.wfile.write(doc)

if __name__=='__main__':
    init(STATE)
    if sys.argv[1:]!=['init']:
        ThreadingHTTPServer.request_queue_size=128
        ThreadingHTTPServer(('127.0.0.1',18978),Handler).serve_forever()
