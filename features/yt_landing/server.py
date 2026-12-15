"""Local-only YouTube discovery API and private funnel, served behind exact Nginx locations."""
import ipaddress
import json
import logging
import re
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs

from features.gpu_offload.gateway import Denied
from features.social_analytics.report import ReportError
from features.tt_landing.server import authorize
from features.tt_drama_resolver.service import sanitize_cover_url
from . import pages,analytics
from .routes import routes,resolve

JSON='application/json; charset=utf-8'
REPORT='/api/social-analytics/yt-landing'
RESOLVE='/api/public/yt-code/resolve'


def drama(cid, ip):
    # Content metadata only. The existing exact 1479 reader has no campaign or code logic.
    conn=HTTPConnection('127.0.0.1',8787,timeout=7)
    try:
        conn.request('GET','/api/public/tt-drama/resolve?content_id='+cid,headers={'X-Real-IP':ip})
        response=conn.getresponse()
        if response.status==404:return None
        if response.status==429:raise Denied(429,'rate_limited')
        if response.status!=200:raise RuntimeError('Metadata unavailable')
        payload=json.loads(response.read(65536))
        item=payload['data']
        if not payload.get('found') or item.get('content_id')!=cid:
            raise RuntimeError('Metadata identity mismatch')
        item['cover_url']=sanitize_cover_url(item.get('cover_url'))
        return item
    finally:conn.close()


def process(path,headers):
    target=urlsplit(path)
    name=target.path
    if name=='/health':return 200,JSON,{'ok':True}
    if name==REPORT:
        actor=authorize(headers.get('Cookie',''))
        return 200,JSON,analytics.render(actor,parse_qs(target.query,keep_blank_values=True,max_num_fields=720))
    if name==pages.SCRIPT_URL:
        return 200,'application/javascript',pages.SCRIPT
    ip=str(ipaddress.ip_address(headers.get('X-Real-IP','127.0.0.1')))
    if name in ('/yt','/yt-code'):
        return 200,'text/html; charset=utf-8',pages.page(headers['X-YT-Arm'],headers['X-YT-Lang'],
                                                   headers['X-YT-Visit'],ip,routes()['codes'])
    feed=re.fullmatch(r'/api/public/yt-discovery/feed/([0-9a-f]{24})/([a-z]{2,5}(?:-[a-z]{2,5})?)/([1-9][0-9]{0,4})\.json',name)
    if feed:
        raw=(pages.folder(feed[1])/'feed'/feed[2]/(feed[3]+'.json')).read_text(encoding='utf8')
        return 200,JSON,pages.localize(raw,min(routes()['codes'],default='')).encode()
    args=parse_qs(target.query,max_num_fields=8,keep_blank_values=True)
    if any(len(v)!=1 for v in args.values()):raise ValueError
    q={k:v[0] for k,v in args.items()}
    if name=='/api/public/yt-discovery/search':
        return 200,JSON,pages.find(q,routes()['codes'])
    if name==RESOLVE:
        item=resolve(q.get('query',''),q.get('source','Search'),q.get('af_adset_id',''),
                     routes()['codes'],lambda cid:drama(cid,ip))
        if not item:return 404,JSON,{'found':False}
        return 200,JSON,{'found':True,'item':item}
    return 404,JSON,{'error':'not_found'}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            code,mime,out=process(self.path,self.headers)
        except Denied as err:
            code,mime,out=err.status,JSON,{'error':err.code}
        except ReportError as err:
            code,mime,out=err.status,JSON,{'message':str(err)}
        except (ValueError,OverflowError):
            code,mime,out=400,JSON,{'error':'invalid_request'}
        except FileNotFoundError:
            code,mime,out=503,JSON,{'error':'snapshot_unavailable'}
        except Exception as err:
            logging.error('YT response failed (%s)',type(err).__name__)
            code,mime,out=503,JSON,{'error':'unavailable'}
        body=out if isinstance(out,bytes) else pages.compact(out).encode()
        self.send_response(code)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','public, max-age=300' if code==200 and mime=='application/javascript' else 'private, no-store')
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    do_HEAD=do_GET
    def log_message(self,*args):pass


if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',18959),Handler).serve_forever()
