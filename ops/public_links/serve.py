"""Loopback only. Sanitize cached/uncached public resolvers and create missing static mirrors."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import os
from pathlib import Path
import threading
import lookup as reverse
from urllib.parse import urlsplit,parse_qs,urlencode

from links import address,connect,materialize,reserve,source,DB,STATE,ROOT
from migrate import tail

ENDPOINTS={'/api/public/tt-code/resolve':('2250',8787),'/api/public/yt-code/resolve':('2284',18959)}


def resolve(db,site,item,q):
    query=q.get('query','')
    mode=item['route_mode']
    iscode=mode=='code_exact'
    if q.get('source','Search') not in ('Search','Featured') or mode not in ('code_exact','published_clone','generic_fallback'):
        raise ValueError('mode')
    if iscode and (len(query)!=4 or item.get('code')!=query.upper()):
        raise ValueError('code')
    if not iscode and item['content_id']!=query:
        raise ValueError('mismatched selection')
    original=source(item['target_url'],site)
    if original.dp!=item['content_id']:
        raise ValueError('mismatched drama')
    if site=='2250' and mode=='generic_fallback':
        if (original.original,original.name,original.channel)!=('0001','TTpost',q.get('source','Search')):
            raise ValueError('mismatched generic route')
    if site=='2250' and mode=='published_clone':
        original=original._replace(channel='TT')
    cid=reserve(db,original)
    clean={k:item[k] for k in ('content_id','cover_url','description','title','language','query_type','route_mode','code') if k in item}
    clean['target_url']=address(site,cid,original.dp)
    return {'found':True,'item':clean}


def forward(target,ip):
    site,port=ENDPOINTS[target.path]
    args=parse_qs(target.query,keep_blank_values=True,max_num_fields=8)
    if any(len(v)!=1 for v in args.values()) or set(args)-{'query','source','af_adset_id'}:
        return 400,{'found':False,'error':'invalid_request'}
    q={k:v[0] for k,v in args.items() if k in ('query','source')}
    upstream=HTTPConnection('127.0.0.1',port,timeout=9)
    try:
        upstream.request('GET',target.path+'?'+urlencode(q),headers={'Host':'ai.yingliangads.com',
            'X-Real-IP':ip,'X-Forwarded-For':ip,'X-Forwarded-Proto':'https'})
        res=upstream.getresponse()
        data=json.loads(res.read(512*1024))
        if res.status!=200 or not data.get('found'):
            return res.status,{'found':False,'error':{400:'invalid_request',404:'not_found',429:'rate_limited'}.get(res.status,'resolver_unavailable')}
        with closing(connect()) as db:
            return 200,resolve(db,site,data['item'],q)
    finally:
        upstream.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,status,payload):
        is_json=not isinstance(payload,bytes)
        if is_json:
            payload=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
        self.send_response(status)
        self.send_header('Content-Type',('application/json' if is_json else 'text/html')+'; charset=utf-8')
        self.send_header('Content-Length',str(len(payload)))
        self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        if self.command!='HEAD':
            self.wfile.write(payload)

    def do_GET(self):
        try:
            target=urlsplit(self.path)
            if target.path=='/health':
                with closing(connect()) as db:
                    ok=bool(db.execute("SELECT 1 FROM meta WHERE key='seed'").fetchone())
                return self.reply(200 if ok else 503,dict(ok=ok))
            if target.path==reverse.API:
                return self.reply(*reverse.dispatch(self.headers.get('Cookie',''),target.query))
            if target.path in ENDPOINTS:
                ip=str(ipaddress.ip_address(self.headers.get('X-Real-IP','127.0.0.1')))
                return self.reply(*forward(target,ip))
            with closing(connect()) as db:
                # Request headers are dropped at Nginx. This value is set only by our map.
                body=materialize(db,target.path,want_h5=self.headers.get('X-DW-Variant')=='/alt')
            return self.reply(200,body)
        except FileNotFoundError:
            return self.reply(404,b'')
        except (BrokenPipeError,ConnectionResetError):
            pass
        except Exception as exc:
            logging.error('projection failed: %s',type(exc).__name__)
            return self.reply(503,{'found':False,'error':'resolver_unavailable'})
    do_HEAD=do_GET


def sweep():
    # Static hits stay on Nginx, including while the service is restarted.
    import time
    while True:
        try:
            tail()
            reverse.index_catalog()
        except Exception as exc:
            logging.error('mirror catch-up failed: %s',type(exc).__name__)
        time.sleep(60)


if __name__=='__main__':
    os.umask(0o027)
    ThreadingHTTPServer.request_queue_size=128
    with closing(connect()) as db:
        db.execute("SELECT 1 FROM meta WHERE key='seed'").fetchone()
        if not os.environ.get('DW_HANDOVER_PORT'):
            threading.Thread(target=sweep,daemon=True).start()
        ThreadingHTTPServer(('127.0.0.1',int(os.environ.get('DW_HANDOVER_PORT','18968'))),Handler).serve_forever()
