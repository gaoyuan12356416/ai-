"""Separate the public address from the publisher's immutable source and receipt."""
import hashlib
import html
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
from typing import NamedTuple
from urllib.parse import parse_qsl, urlencode, urlsplit

try:
    from .h5 import destination as h5_destination
except ImportError:
    from h5 import destination as h5_destination

DISK = Path('/mnt/data-disk')
ROOT = Path(os.environ.get('PUBLIC_LINKS_ROOT', str(DISK/'ai-public-links')))
STATE = ROOT/'state'
DB = STATE/'ids.sqlite3'
PUBLIC = ROOT/'public'
BASE = 'https://www.dramawavew2a.com/ads/101/'
GENERIC = {'2250': {'0001': 'TTpost'}, '2284': {'yt_landing_search': 'YouTubeSearch', 'yt_landing_featured': 'YouTubeFeatured'}}
RESERVED = {k for group in GENERIC.values() for k in group}
# Order matters for the old 19 digit TT namespace.
PATHS = (
    ('/s/', '', '2116', 'x-shared-short-links/public', r'[1-9][0-9]*'),
    ('/s2l-tag/', '.html', '2116', 'x-tag-publisher/s2l', r'[0-9]+'),
    ('/s2l/tt/', '.html', '2250', 'tt-post-publisher/s2l/tt', r'[1-9][0-9]{0,18}'),
    ('/s2l/tt-auto/', '.html', '2250', 'tt-auto-post-public/s2l/tt-auto', r'[1-9][0-9]{0,18}'),
    ('/s2l/', '.html', '2250', 'tt-post-publisher/s2l', r'8[0-9]{18}'),
    ('/s2l/', '.html', '2116', 'x-post-automation/s2l', r'[0-9]+'),
    ('/s2l/fb/', '.html', '2310', 'fb-auto-post-public/s2l/fb', r'[1-9][0-9]{0,18}'),
    ('/s2l/facebook/', '.html', '2310', 'fb-auto-post-public/s2l/facebook', r'[1-9][0-9]{0,18}'),
    ('/s2l/youtube/', '.html', '2284', 'drama-youtube-short-links/s2l/youtube', r'[1-9][0-9]{0,18}'),
)
ROUTES = [(re.compile(re.escape(p)+'('+rx+')'+re.escape(s)), site, DISK/root) for p,s,site,root,rx in PATHS]
CANON = re.compile(rb'<link\s+rel="canonical"\s+href="([^"]+)"', re.I)
ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
SCHEMA = """
CREATE TABLE IF NOT EXISTS links(
    identity TEXT PRIMARY KEY, site TEXT NOT NULL, original TEXT NOT NULL, dp TEXT NOT NULL,
    name TEXT NOT NULL, page TEXT NOT NULL, material TEXT NOT NULL, channel TEXT NOT NULL,
    public TEXT NOT NULL UNIQUE, alias TEXT NOT NULL UNIQUE, created INTEGER NOT NULL DEFAULT (strftime('%s','now')));
CREATE INDEX IF NOT EXISTS original ON links(original);
CREATE TABLE IF NOT EXISTS paths(path TEXT PRIMARY KEY, identity TEXT NOT NULL REFERENCES links(identity),
    source_sha TEXT NOT NULL, body_sha TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS paths_identity ON paths(identity);
CREATE TABLE IF NOT EXISTS reserved(value TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Source(NamedTuple):
    identity: str
    site: str
    original: str
    dp: str
    name: str
    page: str
    material: str
    channel: str


def connect(path=DB, init=False):
    db=sqlite3.connect(path.resolve().as_uri()+('?mode=rwc' if init else '?mode=rw'),uri=True,timeout=12)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    if init:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
    return db


def source(url,site):
    if len(url)>16384 or not url.isprintable():
        raise ValueError('invalid URL')
    parsed=urlsplit(url)
    allowed=[f'/ads/101/{site}/view']
    if site=='2310':
        allowed.append('/ads/0/2049/view')
    if (parsed.scheme!='https' or parsed.netloc!='www.dramawavew2a.com'
            or parsed.path not in allowed or parsed.fragment):
        raise ValueError('unexpected destination')
    pairs=parse_qsl(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=32)
    q=dict(pairs)
    cid,dp,name=q.get('af_c_id',''),q.get('af_dp',''),q.get('c','')
    if len(q)!=len(pairs) or not ID.fullmatch(cid) or not ID.fullmatch(dp) or not name:
        raise ValueError('invalid attribution')
    identity=site+':'+cid
    if site=='2250':
        # A code, original wrapper and published-clone recommendation are the same task.
        identity+=':'+hashlib.sha256((name+'\0'+dp).encode()).hexdigest()
    return Source(identity,site,cid,dp,name,q.get('af_adset_id',''),q.get('af_ad_id',''),q.get('af_channel',''))


def address(site,cid,dp):
    if not ID.fullmatch(cid) or not ID.fullmatch(dp):
        raise ValueError('malformed key')
    return BASE+site+'/view?'+urlencode([('af_c_id',cid),('af_dp',dp)])


MOBO = re.compile(r'https://ai\.yingliangads\.com/m/[A-Za-z0-9_-]{8,64}')


def mobo_routes(db):
    return {key[5:]: value for key,value in db.execute(
        "SELECT key,value FROM meta WHERE key GLOB 'mobo:2116:*'")}


def render(r,cid,routes):
    # An explicit, receipt-backed correction redirects through the native click counter.
    target=routes.get(r.identity)
    if target is None:
        return wrapper(address(r.site,cid,r.dp))
    if r.site!='2116' or not MOBO.fullmatch(target):
        raise ValueError('invalid Mobo route')
    return wrapper(target)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def wrapper(target):
    url=html.escape(target,quote=True)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="referrer" content="no-referrer"><meta http-equiv="Cache-Control" content="no-store">'
            f'<meta http-equiv="refresh" content="0;url={url}"><link rel="canonical" href="{url}">'
            '<title>Redirecting</title><script>location.replace(document.querySelector("link[rel=canonical]").href)</script>'
            f'</head><body><a rel="noreferrer" href="{url}">Continue</a></body></html>\n').encode()


def read_original(path,site):
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError()
    data=path.read_bytes()
    matches=CANON.findall(data)
    if len(matches)!=1 or len(data)>131072:
        raise ValueError('invalid wrapper')
    return source(html.unescape(matches[0].decode()),site),digest(data)


def locate(path):
    if len(path)<50:
        for pattern,site,root in ROUTES:
            match=pattern.fullmatch(path)
            if match:
                return root/(match[1]+'.html'),site
    raise FileNotFoundError()


def inventory():
    for p,s,site,root,rx in PATHS:
        for f in os.scandir(DISK/root):
            if f.name.endswith('.html') and re.fullmatch(rx,f.name[:-5]):
                yield p+f.name[:-5]+s,Path(f.path),site


def lookup(db,key):
    return db.execute("SELECT * FROM links WHERE identity=?",(key,)).fetchone()


def assign(db,r,*,collision=False):
    # Caller takes BEGIN IMMEDIATE before deciding whether an original can still be used.
    old=lookup(db,r.identity)
    if old:
        if tuple(old)[:7]!=r[:7]:
            raise ValueError('frozen fields conflict')
        return old['public']
    choice=r.original
    def taken(value):
        return (value in RESERVED or db.execute('SELECT 1 FROM reserved WHERE value=?',(value[:32],)).fetchone()
                or db.execute('SELECT 1 FROM links WHERE alias=?',(value[:32],)).fetchone())
    if collision or taken(choice):
        choice=secrets.token_hex(16)
        while taken(choice):
            choice=secrets.token_hex(16)
    db.execute("INSERT INTO links(identity,site,original,dp,name,page,material,channel,public,alias) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (*r,choice,choice[:32]))
    return choice


def reserve(db,r):
    # The shared legacy ID is still used by the private resolver. A public
    # landing address belongs to one entry point and one exact content ID.
    if r.site=='2250' and r.original=='0001' and r.name=='TTpost':
        if r.channel not in ('Search','Featured') or r.page or r.material:
            raise ValueError('unexpected generic TikTok source')
        r=r._replace(identity='2250:landing:'+r.channel+':'+r.dp)
    elif r.original in GENERIC.get(r.site,{}) and GENERIC[r.site][r.original]==r.name:
        return r.original
    existing=lookup(db,r.identity)
    if existing:
        return assign(db,r)
    with db:
        db.execute('BEGIN IMMEDIATE')
        return assign(db,r)


def write_public(path,body):
    dest=PUBLIC/path.lstrip('/')
    if dest.is_file():
        if dest.read_bytes()!=body:
            raise ValueError('public wrapper conflict')
        return False
    dest.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=dest.parent,prefix='.stage-')
    try:
        with os.fdopen(fd,'wb') as out:
            out.write(body)
            os.fchmod(out.fileno(),0o640)
        try:
            os.link(tmp,dest)
        except FileExistsError:
            if dest.read_bytes()!=body:
                raise ValueError('concurrent public wrapper conflict')
    finally:
        os.unlink(tmp)
    return True


def h5_body(content_id,cid):
    # Public is the original campaign ID unless the registry had to disambiguate it.
    return wrapper(h5_destination(content_id,cid))


def materialize(db,path,*,want_h5=False):
    original,site=locate(path)
    r,sha=read_original(original,site)
    with db:
        db.execute('BEGIN IMMEDIATE')
        cid=assign(db,r)
        routes=mobo_routes(db)
        body=render(r,cid,routes)
        bind(db,path,r.identity,sha,digest(body))
    companion = None if r.identity in routes else h5_body(r.dp,cid)
    if companion is not None:
        # Publish the variant first so a direct static hit never races a missing H5.
        write_public('/alt'+path,companion)
    write_public(path,body)
    return companion if want_h5 and companion is not None else body


def bind(db,path,key,sha,body_sha):
    old=db.execute('SELECT identity,source_sha,body_sha FROM paths WHERE path=?',(path,)).fetchone()
    if old and tuple(old)!=(key,sha,body_sha):
        raise ValueError('path already mapped')
    if not old:
        db.execute('INSERT INTO paths VALUES(?,?,?,?)',(path,key,sha,body_sha))
