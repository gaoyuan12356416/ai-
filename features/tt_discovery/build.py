"""Publish complete ranked pages, cached cover thumbnails and their matching search index atomically."""
import base64
import hashlib
from io import BytesIO
import html
import json
import os
import re
import shutil
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from string import Template
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request, urlopen

from .server import BASE, STATIC, LOCALES, PAGE_SIZE, folded, language, compact
from .source import catalog

ASSET_URL='/tt-discovery-assets/'
GUIDE_ASSETS=Path(__file__).resolve().parents[2]/'static'/'tt-drama-code-assets'
ESC=html.escape


def picture(url):
    if url and urlsplit(url).hostname in ('static-v10.mydramawave.com','static-v1.mydramawave.com','static-v2.mydramawave.com','static.mydramawave.com') and '?' not in url:
        return url+'?x-oss-process=image/resize,w_320/quality,q_71/format,webp'
    return url


def encode_phone(data,fmt,hero=False):
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        image.thumbnail((480,660) if hero else (224,310),Image.Resampling.LANCZOS)
        buf=BytesIO()
        if fmt=='avif':
            image.convert('RGB').save(buf,'AVIF',quality=50 if hero else 52,speed=6,max_threads=1)
        else:
            image.convert('RGB').save(buf,'WEBP',quality=68 if hero else 70,method=6)
        return buf.getvalue()


def phone_posters(url):
    """Build the two phone variants once. A and desktop keep their existing URLs."""
    name=hashlib.sha256(('phone-224-v2:'+url).encode()).hexdigest()
    folder=BASE/'assets'/'covers'
    result={}
    data=None
    for fmt in ('avif','webp'):
        target=folder/(name+'.'+fmt)
        if not target.is_file():
            if data is None:
                full=folder/(hashlib.sha256(url.encode()).hexdigest()+'.webp')
                try:
                    if full.is_file():
                        data=full.read_bytes()
                    else:
                        with urlopen(Request(url,headers={'User-Agent':'DramaWave-Cover/1.0'}),timeout=6) as response:
                            data=response.read(4*1024*1024+1)
                        if len(data)>4*1024*1024:
                            return result
                except (OSError, ValueError):
                    return result
            try:
                tmp=target.with_suffix('.'+fmt+'.tmp')
                tmp.write_bytes(encode_phone(data,fmt))
                tmp.replace(target)
            except (OSError, ValueError, ImportError, KeyError):
                continue
        result[fmt]=ASSET_URL+'covers/'+target.name
    return result


def phone_sources(images, lazy=False):
    # Native source selection avoids requesting both the small image and its fallback.
    attr='data-srcset' if lazy else 'srcset'
    return ''.join(f'<source type="image/{fmt}" media="(max-width: 759px)" {attr}="{ESC(images[fmt])}">'
                   for fmt in ('avif','webp') if fmt in images)


def first_thumbnail(url):
    """Cache the first visible posters locally so cold visitors share the HTML connection."""
    name=hashlib.sha256(url.encode()).hexdigest()+'.webp'
    target=BASE/'assets'/'covers'/name
    if not target.is_file():
        try:
            from PIL import Image
            with urlopen(Request(url,headers={'User-Agent':'DramaWave-Cover/1.0'}),timeout=8) as response:
                data=response.read(4*1024*1024+1)
            if len(data)>4*1024*1024:
                return url
            with Image.open(BytesIO(data)) as image:
                image.thumbnail((320,440))
                tmp=target.with_suffix('.tmp')
                image.convert('RGB').save(tmp,'WEBP',quality=73,method=4)
                tmp.replace(target)
        except (OSError,ValueError):
            return url
    return ASSET_URL+'covers/'+name


def select_variant(r, lang):
    for v in r['variants']:
        if v['lang']==lang:
            return v,False
    for v in r['variants']:
        if language(v['lang'])==lang or (lang in ('zh-hans','zh-tw') and v['lang'].startswith('zh')):
            return v,False
    for v in r['variants']:
        if language(v['lang'])=='en':
            return v,lang!='en'
    return None,False


def card(r,lang,rank):
    v,fallback=select_variant(r,lang)
    if v:
        return dict(series=r['series'],cid=v['cid'],title=v['title'],lang=v['lang'],fallback=fallback,
                    cover=picture(v['cover']),tags=v['tags'][:3],rank=rank)


def markup(item, position, *, mobile=None):
    modern=mobile is not None
    attr='src' if position<(3 if modern else 2) else 'data-src'
    priority=(' fetchpriority="low"' if modern else ' fetchpriority="high"' if position==0 else '')
    img=(f'<img {attr}="{ESC(item["cover"])}" width="320" height="427" alt="" decoding="async"{priority}>'
         if item['cover'] else '')
    if mobile and item['cover'] in mobile:
        sources=phone_sources(mobile[item['cover']],lazy=attr=='data-src')
        img=f'<picture>{sources}{img}</picture>'
    badge='<span class="language" lang="en">English</span>' if item['fallback'] else ''
    tags=''.join('<span class="tag" dir="auto">'+ESC(t)+'</span>' for t in item['tags'])
    return (f'<button type="button" class="card" data-cid="{ESC(item["cid"])}" data-series="{ESC(item["series"])}" '
            f'data-rank="{item["rank"]}" data-source="Featured"><span class="poster">{img}{badge}</span>'
            f'<span class="info"><span class="name" dir="auto">{ESC(item["title"])}</span>'
            f'<span class="tags">{tags}</span></span></button>')


def index_terms(db, resources):
    for r in resources:
        docs=set()
        for code,cid in r['codes'].items():
            docs.add(('code',code,folded(code),r['series'],'*',cid))
        for v in r['variants']:
            cid,lang=v['cid'],v['lang']
            docs.add(('id',cid,folded(cid),r['series'],lang,cid))
            docs.add(('title',v['title'],folded(v['title']),r['series'],lang,cid))
            for t in v['tags']:
                docs.add(('tag',t,folded(t),r['series'],lang,cid))
        db.executemany('INSERT INTO terms VALUES(?,?,?,?,?,?)',sorted(docs))


def resolver_guard(path):
    """Reuse the exact public validator without fetching an extra script at detail open."""
    data=path.read_bytes()
    if hashlib.sha256(data).hexdigest()!='b6278f6fbcff38bd06ce1fcff4e848010a6ce126392e4f3cc8c4a1ca1b919a39':
        raise ValueError('Review changed TT resolver before embedding its checks')
    src=data.decode('utf8')
    def part(start,end):
        return src[src.index('  '+start):src.index('  '+end)]
    return ('const validateTT=(()=>{\n'+part('const TARGET_ORIGIN','const FEATURED_COVER_HOSTS')+
            part('function normalizeQuery(','function normalizeOrigin(')+
            part('function normalizeSafeToken(','function isSafeFeaturedCover(')+
            'return normalizeCodeResolvePayload;\n})();\n').encode()


def experiment(resources):
    # Public route fields only. No viewer data, completed deep links or cookies in snapshots.
    release=json.loads((BASE/'abc-v1.json').read_text(encoding='utf8'))
    cfg=release['settings']
    target=urlsplit(cfg['row']['l'])
    keys={'is_retargeting','af_reengagement_window','af_inactivity_window','af_click_lookback'}
    if (set(cfg)!={'source','pixel','row'} or
        set(cfg['row'])!={'l','pid','sub5','stid','gld','lb','tp','aip'} or
        target.scheme!='https' or target.netloc!='dramawave.onelink.me' or target.fragment or
        not re.fullmatch(r'/[\w-]+(?:/[\w-]*)?',target.path) or
        any(k not in keys for k,v in parse_qsl(target.query,keep_blank_values=True)) or
        not cfg['row']['pid'] or cfg['row']['tp']==1 or not cfg['source'].startswith('https://')):
        raise ValueError('Invalid TT public OneLink settings')
    base=release['media']
    if not re.fullmatch(r'/tt-discovery-assets/episodes/[0-9a-f]{20}/',base):
        raise ValueError('Invalid TT media release')
    cards=release['cards']
    for c in cards:
        if (set(c)!={'code','content_id','title','language','description','cover_url','poster','routes'} or
            c['poster']!=base+c['code']+'.webp' or set(c['routes'])!={'code','content_id'} or
            any(set(route)!={'c','af_c_id','af_adset','af_adset_id','af_ad','af_ad_id','af_channel'}
                for route in c['routes'].values())):
            raise ValueError('Invalid public episode card')
    ids=[card['content_id'] for card in cards]
    codes=[card['code'] for card in cards]
    if (not cards or len(set(ids))!=len(ids) or len(set(codes))!=len(codes) or
        not all(re.fullmatch(r'[A-Za-z0-9_-]{10,32}',cid) for cid in ids) or
        not all(re.fullmatch(r'[A-Z0-9]{4}',code) for code in codes)):
        raise ValueError('Invalid episode identities')
    # A withdrawn or recycled code must go back through the live resolver.
    published={(code,cid) for r in resources for code,cid in r['codes'].items()}
    pinned=[c for c in cards if (c['code'],c['content_id']) in published]
    return dict(settings=cfg,episodes=dict(base=base,ids=ids,codes=codes),pinned=pinned)


def build(resources, days, *, activate=True):
    modern=Template((STATIC/'modern.html').read_text(encoding='utf8'))
    modern_css=(STATIC/'modern.css').read_text(encoding='utf8').strip()
    extra=json.loads((STATIC/'modern.json').read_text(encoding='utf8'))
    translations={k:dict(v,**extra[k]) for k,v in LOCALES.items()}
    previews=json.loads((STATIC/'previews.json').read_text(encoding='utf8'))
    clips={cid:ASSET_URL+'preview.'+v['sha256'][:16]+'.mp4' for cid,v in previews.items()}
    template=Template((STATIC/'page.html').read_text(encoding='utf8'))
    style=(STATIC/'page.css').read_text(encoding='utf8').strip()
    script=(STATIC/'client.js').read_bytes()
    release=experiment(resources)
    logo=base64.b64encode((STATIC/'logo.webp').read_bytes()).decode()
    bridge_files=list(GUIDE_ASSETS.glob('tt-drama-code-search.*.js'))
    if len(bridge_files)!=1:
        raise RuntimeError('Expected one versioned exact resolver asset')
    bridge='/tt-drama-code-assets/'+bridge_files[0].name
    modern_script=b'\n'.join([resolver_guard(bridge_files[0]),(STATIC/'onelink.js').read_bytes(),
                              (STATIC/'episode.js').read_bytes(),(STATIC/'modern.js').read_bytes(),script])
    langs=set(LOCALES)|{'other'}|{language(v['lang']) for r in resources for v in r['variants']}
    fingerprint=hashlib.sha256(compact([days,resources]).encode())
    for name in ['build.py','server.py','page.css','page.html','client.js','locales.json','logo.webp','source.py',
                 'modern.html','modern.css','modern.js','modern.json','hero.webp','example.webp','previews.json']:
        fingerprint.update((STATIC/name).read_bytes())
    fingerprint.update(bridge.encode())
    fingerprint.update(modern_script)
    fingerprint.update(compact(release).encode())
    version=fingerprint.hexdigest()[:24]
    root=BASE/'snapshots'
    root.mkdir(parents=True,exist_ok=True)
    assets=BASE/'assets'
    (assets/'covers').mkdir(parents=True,exist_ok=True)
    def publish(name,ext,content):
        filename=name+'.'+hashlib.sha256(content).hexdigest()[:16]+'.'+ext
        if not (assets/filename).is_file():
            tmp=assets/(filename+'.tmp')
            tmp.write_bytes(content)
            tmp.replace(assets/filename)
        return ASSET_URL+filename
    asset=publish('discover','js',script)
    detail_asset=publish('modern','js',modern_script)
    full_hero=(STATIC/'hero.webp').read_bytes()
    hero=publish('hero','webp',full_hero)
    phone_hero={}
    for fmt in ('avif','webp'):
        try:
            reduced=encode_phone(full_hero,fmt,hero=True)
            if len(reduced)<len(full_hero):
                phone_hero[fmt]=publish('mobile',fmt,reduced)
        except (OSError, ValueError, ImportError, KeyError):
            continue
    preload=(f'<link rel="preload" as="image" href="{phone_hero["avif"]}" type="image/avif" '
             'media="(max-width: 759px)" fetchpriority="high">' if 'avif' in phone_hero else '')
    example=publish('example','webp',(STATIC/'example.webp').read_bytes())
    target=root/version
    stats=dict(version=version,days=days,resources=len(resources),positive=sum(r['revenue']>0 for r in resources),
               codes=sum(len(r['codes']) for r in resources),languages=len(langs))
    if not target.exists():
        stage=Path(tempfile.mkdtemp(prefix='.building-',dir=root))
        try:
            displays={}
            for lang in sorted(langs):
                chosen=[card(r,lang,i) for i,r in enumerate(resources,1)]
                displays[lang]=[it for it in chosen if it]
            thumbs=sorted({it['cover'] for items in displays.values() for it in items[:2] if it['cover']})
            with ThreadPoolExecutor(max_workers=6) as pool:
                local=dict(zip(thumbs,pool.map(first_thumbnail,thumbs)))
                urls=sorted({it['cover'] for items in displays.values() for it in items[:6] if it['cover']})
                mobile={local.get(url,url):small for url,small in zip(urls,pool.map(phone_posters,urls)) if small}
            (stage/'html').mkdir()
            with closing(sqlite3.connect(str(stage/'index.sqlite3'))) as db:
                db.executescript('''CREATE TABLE terms(kind TEXT,value TEXT,norm TEXT,series TEXT,lang TEXT,cid TEXT);
                CREATE TABLE display(lang TEXT,series TEXT,rank INTEGER,version_lang TEXT,item TEXT,
                PRIMARY KEY(lang,series)) WITHOUT ROWID;''')
                index_terms(db,resources)
                for lang,items in displays.items():
                    for it in items:
                        it['cover']=local.get(it['cover'],it['cover'])
                    db.executemany('INSERT INTO display VALUES(?,?,?,?,?)',[(lang,it['series'],it['rank'],it['lang'],compact(it)) for it in items])
                    directory=stage/'feed'/lang
                    directory.mkdir(parents=True)
                    for start in range(0,max(1,len(items)),PAGE_SIZE):
                        page=1+start//PAGE_SIZE
                        page_data=dict(items=items[start:start+PAGE_SIZE],more=start+PAGE_SIZE<len(items),version=version,page=page)
                        # Manual language changes already fetch this page. Bundle the matching
                        # dictionary there, never the other 22 languages in the initial HTML.
                        if page==1 and lang in translations:
                            page_data['messages']=translations[lang]
                        (directory/(str(page)+'.json')).write_text(compact(page_data),encoding='utf8')
                    ui=lang if lang in LOCALES else 'en'
                    copy=LOCALES[ui]
                    texts={k:ESC(v) for k,v in copy.items()}
                    more=len(items)>PAGE_SIZE
                    texts.update(more_text=texts['more'],more='1' if more else '0',css=style,js=asset,
                                 logo=logo,lang=lang,ui=ui,html_lang={'zh-hans':'zh-Hans','zh-tw':'zh-Hant'}.get(ui,ui),
                                 dir='rtl' if ui=='ar' else 'ltr',version=version,bridge=bridge,
                                 copy=compact(copy).replace('<',r'\u003c'),next_hidden='' if more else ' hidden',
                                 end_hidden=' hidden' if more else '',cards=''.join(markup(it,i) for i,it in enumerate(items[:PAGE_SIZE])))
                    plain=stage/'html'/(lang+'.html')
                    plain.write_text(template.substitute(texts),encoding='utf8')
                    os.link(plain,stage/'html'/('a-'+lang+'.html'))
                    modern_cards=[markup(it,i,mobile=mobile) for i,it in enumerate(items[:PAGE_SIZE])]
                    variant=dict(texts,css=modern_css,js=detail_asset,hero=hero,example=example,
                                 hero_sources=phone_sources(phone_hero),preload=preload,
                                 picks_html=''.join(modern_cards[:6]),cards=''.join(modern_cards))
                    variant.update({key:ESC(value) for key,value in extra[ui].items()})
                    variant['copy']=compact(dict(strings={ui:translations[ui]},clips=clips,**release)).replace('<',r'\u003c')
                    for arm in ('b','c'):
                        viewer=' data-viewer="__TT_VIEWER__"' if arm=='c' else ''
                        content=modern.substitute(variant,arm=arm,viewer=viewer)
                        (stage/'html'/(arm+'-'+lang+'.html')).write_text(content,encoding='utf8')
                db.execute('CREATE INDEX terms_tag ON terms(kind,norm)')
                db.commit()
                if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                    raise RuntimeError('Search index verification failed')
            (stage/'manifest.json').write_text(compact(stats))
            stage.chmod(0o755)
            stage.rename(target)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    if not activate:
        return stats
    previous=(BASE/'current').resolve()
    link=BASE/'.next'
    link.unlink(missing_ok=True)
    link.symlink_to(target)
    link.replace(BASE/'current')
    # Keep old page cursors usable for two weeks; the previous complete release is always retained.
    cutoff=(datetime.now(timezone.utc)-timedelta(days=14)).timestamp()
    for old in root.iterdir():
        if old.name.isalnum() and len(old.name)==24 and old not in (target,previous) and old.stat().st_mtime<cutoff:
            shutil.rmtree(old)
    return stats


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--stage',action='store_true')
    print(compact(build(*catalog(datetime.now(timezone.utc)),activate=not parser.parse_args().stage)),flush=True)
