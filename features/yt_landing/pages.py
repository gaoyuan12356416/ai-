"""Reuse ranked presentation snapshots and media. No TikTok route data leaves this adapter."""
import hashlib
import html
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl,parse_qs
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from features.tt_discovery.server import BASE as DISPLAY, STATIC, compact, search
from features.social_analytics.warehouse_refresh import atomic_json
from .routes import BASE, ROOT, CONTENT

HERE = Path(__file__).parent
ICON = '<symbol id="ic-tt" viewBox="0 0 24 24"><rect y="4" width="24" height="16" rx="5" fill="#ff0033"/><path fill="#fff" d="M10 8v8l7-4z"/></symbol>'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError('Unexpected W2A redirect')


def settings():
    # Bare server-rendered HTML only. No campaign, cookie, JS, tracking or CTA.
    req=Request(BASE,headers={'User-Agent':'YT-ConfigurationVerifier/1.0'})
    with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=10) as res:
        body=res.read(2*1024*1024).decode('utf8')
    marker=re.search(r'(?:let|var|const)\s+link\s*=\s*',body)
    sdk=re.search('src="([^"]*fb_tt_drama_campaign.js[^"]*)"',body)
    if not marker or not sdk:
        raise ValueError('No W2A settings')
    links=json.JSONDecoder().raw_decode(body[marker.end():])[0]
    pixel=parse_qs(urlsplit(html.unescape(sdk[1])).query)['p'][0]
    selected=[item for item in links if str(item.get('stid'))=='2284']
    if len(selected)!=1 or not pixel.isdigit():
        raise ValueError('Invalid 2284 configuration')
    row={k:selected[0][k] for k in ('l','pid','sub5','stid','gld','lb','tp','aip')}
    url=urlsplit(row['l'])
    keys={'is_retargeting','af_reengagement_window','af_inactivity_window','af_click_lookback'}
    if (url.scheme!='https' or url.netloc!='dramawave.onelink.me' or url.fragment
            or not re.fullmatch(r'/[\w-]+(?:/[\w-]*)?',url.path)
            or any(k not in keys for k,v in parse_qsl(url.query,keep_blank_values=True))
            or not row['pid'] or int(row['tp'])==1 or str(row['sub5'])!='101'):
        raise ValueError('Unverified YouTube OneLink')
    return dict(source=BASE,pixel=pixel,row=row)


def bundle():
    def read(name):
        return (STATIC/name).read_text(encoding='utf8')
    client=read('client.js')
    first=client.index('  function bridge()')
    after=client.index('  function closeSuggest()')
    client=(client[:first]+(HERE/'bridge.js').read_text(encoding='utf8')+client[after:])
    client=client.replace('/api/public/tt-','/api/public/yt-').replace("'/tt'","'/yt'").replace("'/tt-code'","'/yt-code'")
    onelink=read('onelink.js')
    link=onelink[:onelink.index('// Called only after')]
    preset=onelink[onelink.index('function presetTT('):onelink.index('function pinnedRoute(')]
    modern=read('modern.js').replace("input.value='A09G'","input.value=config.example||''")
    return '\n'.join([link,preset, read('episode.js'),modern,client]).encode('utf8')


SCRIPT=bundle()
SCRIPT_URL='/yt-assets/yt-bridge.'+hashlib.sha256(SCRIPT).hexdigest()[:16]+'.js'


def localize(text, example=''):
    return (text.replace('TikTok','YouTube Shorts').replace('A09G',example or 'YT01')
            .replace('👉 Open the link in my bio to watch.', '👉 Open the link on my channel to watch.'))


def page_from(source, cfg, example):
    # Keep the deployed markup, initial cards and responsive picture tags intact.
    match=re.search(r'<script type="application/json" id="copy">(.+?)</script>',source,re.S)
    if not match:
        raise ValueError('Missing localized data')
    raw=json.loads(match[1])
    if 'strings' in raw:
        episodes=raw['episodes']
        raw=dict(strings=raw['strings'],clips=raw['clips'],settings=cfg,example=example,
                 episodes=dict(ids=episodes['ids'],base=episodes['base'],codes=[]),pinned=[])
    data=compact(raw).replace('<',r'\u003c')
    body=source[:match.start(1)]+data+source[match.end(1):]
    body,n=re.subn(r'src="/tt-discovery-assets/(?:discover|modern)\.[a-f0-9]{16}\.js"','src="'+SCRIPT_URL+'"',body)
    if n!=1:raise ValueError('Unexpected discovery asset')
    body=re.sub(r' data-bridge="[^"]*"', '',body)
    body=re.sub(r'<symbol id="ic-tt".+?</symbol>', ICON, body)
    body=body.replace('__TT_VISIT__','__YT_VISIT__').replace('__TT_VIEWER__','__YT_VIEWER__')
    return localize(body,example)


@lru_cache(maxsize=144)
def cached_page(folder, arm, lang, example):
    file=folder/'html'/(arm+'-'+lang+'.html')
    if not file.exists():file=folder/'html'/(arm+'-other.html')
    cfg=json.loads((ROOT/'settings.json').read_text())
    return page_from(file.read_text(encoding='utf8'),cfg,example)


def page(arm, lang, visit, viewer, codes):
    if arm not in ('a','b','c') or not re.fullmatch('[0-9a-f]{32}',visit):
        raise ValueError
    if not re.fullmatch('[a-z]{2,5}(?:-[a-z]{2,5})?',lang):
        raise ValueError
    example=min(codes,default='')
    text=cached_page((DISPLAY/'current').resolve(),arm,lang,example)
    if not example:
        text=text.replace('id="try"','id="try" hidden disabled')
    return text.replace('__YT_VISIT__',visit).replace('__YT_VIEWER__',viewer).encode('utf8')


def folder(version):
    if not re.fullmatch('[0-9a-f]{24}',version):raise ValueError
    root=DISPLAY/'snapshots'/version
    if not (root/'index.sqlite3').is_file():raise FileNotFoundError
    return root


def find(args,codes):
    q=args.get('q','').strip()
    version=args.get('v','')
    lang=args.get('lang','en')
    n=int(args.get('page','1'))
    mode=args.get('mode','results')
    tag=args.get('kind')=='tag'
    if (not 1<=n<=10000 or len(q)>120 or mode not in ('results','suggest') or
            not re.fullmatch('[a-z]{2,5}(?:-[a-z]{2,5})?',lang)):raise ValueError
    # Code suggestions are read only from published YT routes, even during cold start.
    result=search(folder(version)/'index.sqlite3',q,lang,mode,tag,n, include_codes=False)
    if not tag and n==1 and re.fullmatch('[A-Za-z0-9]{1,4}',q):
        extra=[]
        for code,r in codes.items():
            if code.startswith(q.upper()):
                cid=r['content_id']
                card=dict(cid=cid,title=r.get('drama_name') or cid,lang=r['language'],series=cid,
                          rank='',tags=[],cover='',fallback=False)
                extra.append(dict(card=card,kind='code',value=code,matched_id=cid))
                if len(extra)>=6:break
        result['items']=extra+result['items']
        if mode=='suggest':result['items']=result['items'][:6]
    return dict(result,version=version)


if __name__=='__main__':
    atomic_json(ROOT/'settings.json',settings())
    print('Verified YouTube OneLink destination and 2284 site')
