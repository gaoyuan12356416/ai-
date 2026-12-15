"""Read-only Meta calls. Keep credentials and API error payloads out of artifacts/logs."""
import concurrent.futures
import hashlib
import logging
import re
import threading
import time
import requests

from catalog import ROOT, archive, compact, key_for, unpack
from source import mysql, chunks

LOG = logging.getLogger('dw-fb')
LINKS = ROOT/'links'
FIELDS = ('id,account_id,campaign_id,name,preview_shareable_link,'
          'creative{id,video_id,effective_object_story_id,object_story_spec{video_data{video_id}}}')
URL = re.compile(r'https://fb\.me/[A-Za-z0-9_-]+')
LIMITS = {4,17,32,613,190,80004,80000}


class Reader:
    def __init__(self):
        self.local = threading.local()
        self.token = None
        self.stop = threading.Event()

    def login(self):
        if self.token is None:
            self.token = mysql("SELECT accessToken FROM ads_facebook_info "
                               "WHERE user_id=1 AND accessToken<>'' LIMIT 1").strip().decode()
            if not self.token:
                raise RuntimeError("Meta credentials unavailable")

    def get(self, ids, fields):
        if self.stop.is_set():
            return {}
        if not hasattr(self.local, 'session'):
            self.local.session = requests.Session()
        for _ in range(2):
            try:
                res = self.local.session.get('https://graph.facebook.com/v25.0/',
                    params={'ids':','.join(ids),'fields':fields},
                    headers={'Authorization':'Bearer '+self.token},timeout=(4,20))
                usage = max([float(m) for header in ('x-app-usage','x-business-use-case-usage','x-ad-account-usage')
                    for m in re.findall(r'"(?:call_count|total_cputime|total_time|acc_id_util_pct)"\s*:\s*([0-9.]+)',
                                        res.headers.get(header,''))]+[0])
                data = res.json()
                code = data.get('error',{}).get('code')
                if code in LIMITS or usage>60 or res.status_code==429:
                    self.stop.set()
                    LOG.warning('deferred Meta requests, code=%s usage=%s',code,usage)
                if not code and res.ok:
                    time.sleep(0.25 if usage<35 else 1.2)
                    return data
                if self.stop.is_set():
                    break
            except (requests.RequestException,ValueError):
                LOG.info('retrying Meta read')
            time.sleep(1)
        return {}

    def orphans(self, missing):
        if not missing:
            return {}
        self.login()
        result = {}
        for ids in chunks([str(k) for k in missing],50):
            if self.stop.is_set():
                break
            data = self.get(ids,'id,account_id,campaign_id,name,campaign{id,name},creative{id}')
            for k in ids:
                ad = data.get(k,{})
                acct,cp = ad.get('account_id'),ad.get('campaign_id')
                cmp = ad.get('campaign') or {}
                if ad.get('id')!=k or acct!=str(missing[int(k)]) or not cp or cmp.get('id')!=cp:
                    continue
                name = ad.get('name','')
                group = cmp.get('name','').lower()
                if (group.startswith(('aishehui_fb_short_','kunluncq_')) and '_dramawave_' in group
                        and name.lower().startswith('short_')):
                    result[k] = [acct,cp,(ad.get('creative') or {}).get('id',''),name]
                else:
                    result[k] = [acct,'0','0','']
        LOG.info("resolved absent publications %d/%d",len(result),len(missing))
        return result

    def batch(self, items):
        data = self.get([i[1] for i in items],FIELDS)
        out = {}
        for label, k, act, cr in items:
            ad = data.get(k,{})
            creative = ad.get('creative') or {}
            if (ad.get('id')!=k or ad.get('account_id')!=act or creative.get('id')!=cr or
                    key_for(ad.get('name'))!=label):
                continue
            url = ad.get('preview_shareable_link') or ''
            if not URL.fullmatch(url):
                continue
            src = ((creative.get('object_story_spec') or {}).get('video_data') or {}).get('video_id','')
            vid = creative.get('video_id') or ''
            out[label]=[k,src,vid,cr,creative.get('effective_object_story_id') or '',url,0 if vid else 2,'',0]
        return out

    def fill(self, needed, links, *, budget=750):
        if not needed or not budget:
            return
        self.login()
        LINKS.mkdir(exist_ok=True)
        deadline = time.monotonic()+budget
        to_fetch = sorted(needed,key=lambda n:(-needed[n][0][0],n))
        for pos in range(3):
            items = [(name,*needed[name][pos][1:]) for name in to_fetch
                     if name not in links and len(needed[name])>pos]
            if not items:
                continue
            with concurrent.futures.ThreadPoolExecutor(3) as pool:
                for part in chunks(items,500):
                    if self.stop.is_set() or time.monotonic()>=deadline:
                        return
                    output = {}
                    for batch in pool.map(self.batch,chunks(part,50)):
                        output.update(batch)
                    if output:
                        raw = compact(output)
                        archive(LINKS/(hashlib.sha256(raw).hexdigest()[:20]+'.gz'),raw)
                        links.update(output)
        LOG.info('references still waiting %d',sum(name not in links for name in needed))


def references():
    result = {}
    for fp in sorted(LINKS.glob('*.gz')):
        result.update(unpack(fp))
    for ref in result.values():
        if not ref[2]:
            ref[6] = 2
    return result


def post_fallback(remaining):
    # Map actual page and post IDs; never infer a video ID for a generic post.
    found = {}
    byad = {r[0][1]:(name,r[0][3]) for name,r in remaining.items()}
    for group in chunks(sorted(byad),1500):
        ids = ','.join("'%d'" % int(k) for k in group)
        sql = ("SELECT ad_id,page_id,post_id FROM ads_facebook_auto_page FORCE INDEX(idx_ad) "
               "WHERE ad_id IN ("+ids+") AND page_id<>'' AND post_id<>''")
        for line in mysql(sql).decode().splitlines():
            ad,page,post = line.split('\t')
            if ad in byad and page.isdecimal() and post.isdecimal():
                name,cr = byad[ad]
                found[name] = [ad,'','',cr,page+'_'+post,'',2,'',0]
    return found
