"""Promote allowlisted public settings from the two approved TT pages to a fresh build file."""
import argparse
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError('Unexpected redirect from local resolver')


def verify(test, message):
    if not test:
        raise ValueError(message)


def verify_route(settings, card, kind):
    query = card[kind]
    endpoint = 'http://127.0.0.1:8787/api/public/tt-code/resolve?' + urlencode(dict(query=query,source='Search'))
    req = Request(endpoint, headers={'User-Agent':'TT-ABC-release-monitor','Accept':'application/json'})
    with build_opener(ProxyHandler({}), LocalOnly()).open(req,timeout=12) as response:
        data = json.load(response)
    item = data['item']
    verify(data['found'] and item['content_id']==card['content_id'] and item['query_type']==kind,
           'Live drama no longer matches approved episode')
    verify(item['route_mode']==('code_exact' if kind=='code' else 'published_clone'), 'Route mode changed')
    target = urlsplit(item['target_url'])
    verify(target.scheme+'://'+target.netloc+target.path==settings['source'] and not target.fragment,
           'Unexpected W2A destination')
    fields = parse_qsl(target.query, keep_blank_values=True)
    expected = dict(card['routes'][kind],af_dp=card['content_id'])
    verify(len(fields)==len(expected) and dict(fields)==expected, 'Live route changed. Review attribution before activation')
    verify(item.get('cover_url')==card['cover_url'], 'Pilot artwork changed')


def promote(pages,media,output):
    verify(re.fullmatch('[a-f0-9]{20}',media.name), 'Use a versioned episode directory')
    path = '/tt-discovery-assets/episodes/'+media.name+'/'
    settings, cards = None, []
    for code,cid in [('10P8','ITWJz5kGua'),('O2S9','vR9TFN2V6R')]:
        html = (pages/(code+'.html')).read_text(encoding='utf8')
        current = json.loads(re.search(r'const settings\s*=\s*([^\n]+?);\s*\n',html)[1])
        verify(not settings or settings==current,'Different OneLink configurations')
        settings = current
        verify(re.fullmatch(r'https://www\.dramawavew2a\.com/ads/\d+/\d+/view',settings['source']),
               'Unexpected W2A origin')
        card = json.loads(re.search(r'id="pilotSeed">(.+?)</script>',html)[1])
        verify(card['content_id']==cid and card['code']==code,'Unexpected episode identity')
        for kind in ['code','content_id']:
            verify_route(settings,card,kind)
        card['poster'] = path+code+'.webp'
        for asset in [code+'.webp',code+'.avif','hls.light.min.js','LICENSE.txt',cid+'/master.m3u8',
                      cid+'/360/stream.m3u8',cid+'/360/s0000.ts',cid+'/mobile.mp4']:
            verify((media/asset).stat().st_size>0,'Episode release incomplete')
        cards.append(card)
    with output.open('x',encoding='utf8') as f:
        json.dump(dict(media=path,settings=settings,cards=cards),f,ensure_ascii=False)
    print('Verified both episodes and four public routes against the local resolver')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for key in ['pages','media','output']:
        parser.add_argument(key,type=Path)
    args=parser.parse_args()
    promote(args.pages,args.media,args.output)
