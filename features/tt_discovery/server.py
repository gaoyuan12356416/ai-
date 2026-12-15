"""Public, version-pinned resource discovery; each request reads only a local index."""
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from opencc import OpenCC

BASE = Path('/mnt/data-disk/tt-resource-discovery')
STATIC = Path(__file__).parent
LOCALES = json.loads((STATIC/'locales.json').read_text(encoding='utf8'))
VERSION = re.compile('[a-f0-9]{24}')
PAGE_SIZE = 12
CONVERTER = OpenCC('t2s')


@lru_cache(maxsize=24000)
def folded(value):
    value = unicodedata.normalize('NFKC',value).strip().casefold()
    if any('\u3400' <= char <= '\ufaff' for char in value):
        value = CONVERTER.convert(value)
    return ' '.join(value.split())


def language(tag):
    tag = tag.lower().replace('_','-')
    parts = tag.split('-')
    if parts[0]=='zh':
        return 'zh-tw' if set(parts) & {'hant','hk','tw','mo'} else 'zh-hans'
    return {'fil':'tl','in':'id','iw':'he','no':'nb'}.get(parts[0],parts[0])


def compact(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def search(path, q, lang, mode, only_tag, page, *, include_codes=True):
    term = folded(q)
    if not term:
        return {'items':[], 'more':False}
    db_uri = path.resolve().as_uri()+'?mode=ro&immutable=1'
    with closing(sqlite3.connect(db_uri,uri=True,timeout=1)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute('SELECT 1 FROM display WHERE lang=? LIMIT 1',(lang,)).fetchone():
            lang = 'other'
        # A searchable tag can be outside the three tags printed on the card.
        where = "t.kind='tag' AND t.norm=?" if only_tag else "instr(t.norm,?)>0"
        if not include_codes:
            where += " AND t.kind<>'code'"
        sql = f"""SELECT t.kind,t.value,t.norm,t.cid,t.series,d.item
            FROM terms t JOIN display d ON d.lang=? AND d.series=t.series
            WHERE {where}
            ORDER BY CASE WHEN t.norm=? THEN 0 WHEN instr(t.norm,?)=1 THEN 1 ELSE 2 END,
            CASE WHEN t.kind IN ('code','id') AND t.norm=? THEN 0
                 WHEN t.lang=d.version_lang THEN 1 WHEN t.lang='*' THEN 2 ELSE 3 END,
            CASE t.kind WHEN 'title' THEN 0 WHEN 'tag' THEN 1 WHEN 'code' THEN 2 ELSE 3 END,
            d.rank, length(t.value),t.value,t.cid"""
        seen=set()
        items=[]
        start=0 if mode=='suggest' else (page-1)*PAGE_SIZE
        limit=6 if mode=='suggest' else PAGE_SIZE
        for row in db.execute(sql,(lang,term,term,term,term)):
            kind=row['kind']
            if kind=='title' or (kind=='tag' and mode=='results'):
                key=('resource',row['series'])
            else:
                key=(kind,row['norm'] if kind=='tag' else row['value'])
            if key in seen:
                continue
            seen.add(key)
            if len(seen)<=start:
                continue
            if len(items)==limit:
                return {'items':items,'more':mode=='results'}
            card=json.loads(row['item'])
            items.append(dict(card=card,kind=kind,value=row['value'],matched_id=row['cid']))
    return {'items':items,'more':False}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            parts=urlsplit(self.path)
            args=parse_qs(parts.query,max_num_fields=8)
            get=lambda key,default='':args.get(key,[default])[0]
            version=get('v')
            root=BASE/'snapshots'
            if version and not VERSION.fullmatch(version):
                raise ValueError
            directory=(root/version if version else BASE/'current').resolve()
            if directory.parent!=root.resolve():
                raise FileNotFoundError
            lang=get('lang','en')
            if lang!='other' and not re.fullmatch('[a-z]{2,3}(-[a-z]{2,5})?',lang):
                raise ValueError
            page=int(get('page','1'))
            if not 1<=page<=10000:
                raise ValueError
            if parts.path=='/api/public/tt-discovery/search':
                q=get('q').strip()
                mode=get('mode','results')
                if len(q)>120 or mode not in ('results','suggest'):
                    raise ValueError
                if not (directory/'index.sqlite3').is_file():
                    raise FileNotFoundError
                result=search(directory/'index.sqlite3',q,lang,mode,get('kind')=='tag',page)
                result['version']=directory.name
                self.reply(200,compact(result).encode(),'application/json; charset=utf-8','private, max-age=60')
            else:
                raise FileNotFoundError
        except (ValueError,OverflowError):
            self.reply(400,b'{"error":"invalid_request"}','application/json','no-store')
        except FileNotFoundError:
            self.reply(404,b'{"error":"unavailable"}','application/json','no-store')
        except (sqlite3.Error,OSError):
            self.reply(503,b'{"error":"unavailable"}','application/json','no-store')

    def reply(self,status,data,mime,cache):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control',cache)
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):
            pass

    def log_message(self, *_):
        pass


if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',18947),Handler).serve_forever()
