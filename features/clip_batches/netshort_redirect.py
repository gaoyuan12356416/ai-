"""Durable NetShort redirects. No draft, cookie, visitor IP or raw agents in the public ledger."""
from contextlib import closing
import logging
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from ai_video_editing.runtime import check
from .store import now

BASE = 'https://ai.yingliangads.com/n/'
CODE = r'[a-zA-Z0-9_-]{16}'
LOG = logging.getLogger('clip-batches')


def database(store):
    return Path(store.path).with_name('netshort-links.sqlite3')


def safe_target(url):
    if not isinstance(url, str) or not re.fullmatch(r'[!-~]{1,4096}',url) or '\\' in url:
        return False
    try:
        p=urlsplit(url)
    except ValueError:
        return False
    return (p.scheme=='https' and not p.fragment and
            ((p.netloc=='dms.netshortpay.com' and re.fullmatch(r'/api/base/n/[\w-]+',p.path) is not None)
             or (p.netloc=='cps.videocps.com' and len(p.path)>1 and not p.path.startswith('//'))))


def bind(store, creator, media, lane, external, receipt):
    """One opaque URL per ownership-scoped, successful, frozen CPS request."""
    check(safe_target(receipt.get('url')) and receipt.get('id') and receipt.get('request'),
          'link','未取得有效的麦芽推广地址，请核对原建链记录',409)
    scope=(creator,receipt['request'])
    snapshot=(receipt['id'],receipt['url'],media['cid'],media['material_id'],media['task'],lane,external)
    with closing(sqlite3.connect(database(store),timeout=5)) as db, db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS urls(
                code TEXT PRIMARY KEY, creator TEXT NOT NULL, request TEXT NOT NULL,
                link_id TEXT NOT NULL, target TEXT NOT NULL, story TEXT NOT NULL,
                material TEXT NOT NULL, task TEXT NOT NULL, lane TEXT NOT NULL,
                external TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(creator, request));
            CREATE TABLE IF NOT EXISTS visits(
                code TEXT NOT NULL, day TEXT NOT NULL, automated INTEGER NOT NULL,
                n INTEGER NOT NULL, PRIMARY KEY(code,day,automated));
        """)
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("""SELECT code,link_id,target,story,material,task,lane,external
                          FROM urls WHERE creator=? AND request=?""",scope).fetchone()
        if row:
            check(row[1:]==snapshot, 'link_conflict','原推广回执或目标不一致，短链未变更',409)
            code=row[0]
        else:
            code=secrets.token_urlsafe(12)
            db.execute("INSERT INTO urls VALUES(?,?,?,?,?,?,?,?,?,?,?)",(code,*scope,*snapshot,now()))
    return dict(id=receipt['id'],request=receipt['request'],url=BASE+code)


def resolve(store, code):
    path=database(store)
    if not re.fullmatch(CODE,code) or not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        row=db.execute("SELECT target FROM urls WHERE code=?",(code,)).fetchone()
        return row[0] if row and safe_target(row[0]) else None


def record(store,code,agent):
    automated=int(not agent or bool(re.search('bot|crawler|spider|facebookexternalhit|preview|curl/|wget/|python-requests',agent,re.I)))
    try:
        with closing(sqlite3.connect(database(store),timeout=0.1)) as db, db:
            db.execute("""INSERT INTO visits VALUES(?,?,?,1)
                         ON CONFLICT(code,day,automated) DO UPDATE SET n=n+1""",(code,now()[:10],automated))
    except sqlite3.Error:
        LOG.warning('NetShort click aggregate unavailable')


def redirect(handler,path):
    store=handler.server.coordinator.store
    code=path[3:]
    target=resolve(store,code) if handler.command in ('GET','HEAD') else None
    handler.send_response(302 if target else 404)
    if target:
        handler.send_header('Location',target)
    handler.send_header('Content-Length','0')
    handler.send_header('Cache-Control','no-store')
    handler.send_header('Referrer-Policy','no-referrer')
    handler.send_header('X-Robots-Tag','noindex')
    handler.end_headers()
    if target and handler.command=='GET':
        record(store,code,handler.headers.get('User-Agent',''))
