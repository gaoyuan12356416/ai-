"""Refresh public trends and channel observations outside posting processes."""
import argparse
import collections
import concurrent.futures
from contextlib import closing
from datetime import datetime, timezone, timedelta
import html
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import requests

from . import CACHE, LOCALES, TTL, fold, local, locale

LOG = logging.getLogger(__name__)
DISK = Path("/mnt/data-disk")
TT_URL = "https://sourcevine.io/tools/tiktok-trending-hashtags/"
X_URL = "https://trends24.in/"
GT = "https://trends.google.com/trends/"
TT_MARKETS = set("US GB CA AU MX DE FR IT ES JP KR ID TH BR VN PH MY".split())
PERIOD = {"x": 3300, "fb": 3*3600, "tt": 12*3600, "youtube": 22*3600}

def get(session,url,**params):
    resp=session.get(url,params=params,timeout=(4,12))
    resp.raise_for_status()
    if len(resp.content)>5_000_000:
        raise ValueError("excess response")
    return resp.content.decode("utf8","replace")

def yt(session,lang,config):
    geo=config["geo"]
    # Use the same locale and cookie session as Explore; do not retry a rate limit here.
    session.headers["Accept-Language"] = lang + "-" + geo + "," + lang + ";q=0.9"
    session.get(GT.rstrip("/"),params=dict(hl=lang,geo=geo),timeout=(4,12)).raise_for_status()
    def call(path, payload, **extra):
        text=get(session,GT+"api/"+path,hl=lang,tz=0,req=json.dumps(payload,separators=(",",":")),**extra)
        return json.loads(text[text.index("{"):])
    terms=config["terms"]
    end=datetime.now(timezone.utc).date()-timedelta(days=1)
    dates="%s %s"%(end-timedelta(days=6),end)
    data=call("explore",dict(comparisonItem=[dict(keyword=t,geo=geo,time=dates) for t in terms],
                             category=0,property="youtube"))
    widget=next(w for w in data["widgets"] if w.get("id")=="TIMESERIES")
    req=widget["request"]
    if req["requestOptions"]["property"]!="youtube":
        raise ValueError("wrong property")
    result=call("widgetdata/multiline",req,token=widget["token"])["default"]
    if len(result["timelineData"])!=7 or any(row.get("isPartial") for row in result["timelineData"]):
        raise ValueError("partial")
    if len(result["averages"])!=len(terms):
        raise ValueError("terms")
    return "google_trends_youtube_7d",time.time(),list(zip(terms,result["averages"]))

def tt_data(text):
    # Only use the visible country ranking's dated ItemList. No tokens or private APIs.
    stamp=re.search(r"\bread ([A-Z][a-z]{2} \d{1,2}, 20\d\d)",html.unescape(re.sub(r"<[^>]+>"," ",text)))
    if not stamp:
        raise ValueError("no chart date")
    date=datetime.strptime(stamp[1],"%b %d, %Y").replace(tzinfo=timezone.utc)
    items=re.findall(r'"position":(\d+),"url":"https://www\.tiktok\.com/tag/[^"]+","name":"#([^"]+)"',text)
    return "sourcevine_tiktok_7d",date.timestamp(),[(word,101-int(rank)) for rank,word in items[:100]]

def x_data(text):
    results=[]
    times=[]
    for stamp, body in re.findall(r'data-timestamp=["\x27]?(\d+(?:\.\d+)?)[^>]*>[^<]*</h3>\s*<ol [^>]*>(.*?)</ol>',text,re.S):
        if 0<=time.time()-float(stamp)<10800:
            words=re.findall(r'<a [^>]*class=["\x27]?trend-link["\x27]?[^>]*>([^<]+)</a>',body)
            if words:
                times.append(float(stamp))
                results.extend((html.unescape(t).lstrip("#"),100-i) for i,t in enumerate(words[:50]))
    return "trends24_x",max(times,default=0),results

def connect(path):
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)
    db.execute("PRAGMA query_only=ON")
    return db

def engagement(platform):
    """Only published IDs with actual channel measurements. No proxy search volume."""
    fb=platform=="fb"
    product="facebook" if fb else "x"
    eff=DISK/"social-material-effects"/(product+".sqlite3")
    since=(datetime.now(timezone.utc)-timedelta(days=7)).isoformat(timespec="seconds")
    with closing(connect(eff)) as db:
        metrics={str(pid):(locale(lang),int(views)) for pid,lang,views in db.execute(
            "SELECT post_id,language,views FROM posts WHERE published_at>=? AND views>0 AND metrics_at>=?",
            (since,since))}
    groups=collections.defaultdict(lambda:collections.defaultdict(dict))
    if fb:
        path=DISK/"fb-auto-post-publisher/fb-auto-post.sqlite3"
        queries=[(path,"SELECT page_id,graph_post_id,message_text FROM fb_auto_task WHERE status='published' AND completed_at_utc>=? ORDER BY rowid DESC LIMIT 30000"),
                 (path,"SELECT page_id,graph_post_id,caption FROM fb_video_task WHERE graph_post_id<>'' AND updated_at_utc>=? ORDER BY rowid DESC LIMIT 30000")]
    else:
        queries=[(p,"SELECT account_id,x_post_id,post_text FROM x_post_publish_log WHERE x_post_id<>'' AND published_at>=? ORDER BY rowid DESC LIMIT 30000")
                 for p in (DISK/"x-tag-publisher/posts.sqlite3",Path("/var/lib/x-post-automation/accounts.sqlite3"))]
    for path,sql in queries:
        try:
            with closing(connect(path)) as db:
                deadline=time.monotonic()+5
                db.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
                for account,post,body in db.execute(sql,(since,)):
                    pid=str(post)
                    if fb and "_" not in pid:
                        pid=str(account)+"_"+pid
                    if pid not in metrics:
                        continue
                    lang,views=metrics[pid]
                    for tag in re.findall(r"(?:^|\s)#([^\s#]{2,64})",body or ""):
                        if local(tag,lang):
                            groups[lang][tag][pid]=views
        except sqlite3.Error as exc:
            LOG.warning("%s historical caption source %s: %s",platform,path.name,str(exc)[:90])
    # Dampen outliers and avoid ranking a single low-impression appearance.
    return {lang:[(word,round(sum(math.log1p(v) for v in posts.values()),3))
                  for word,posts in tags.items() if len(posts)>1 or max(posts.values())>=100]
            for lang,tags in groups.items()}

def save(platform,lang,src,stamp,rows):
    now=time.time()
    if not 0<=now-stamp<=TTL[platform]:
        raise ValueError("stale source")
    seen=set()
    ranked=[]
    for word,score in sorted(rows,key=lambda item:item[1],reverse=True):
        if not isinstance(word,str) or not 2<=len(word)<=80 or fold(word) in seen or score<=0:
            continue
        seen.add(fold(word))
        ranked.append(dict(word=word,score=score))
        if len(ranked)>=400:
            break
    if not ranked:
        raise ValueError("empty ranking")
    directory=CACHE/platform
    directory.mkdir(parents=True,exist_ok=True)
    data=dict(platform=platform,lang=lang,geo=LOCALES[lang]["geo"],as_of=stamp,refreshed=now,source=src,ranked=ranked)
    with tempfile.NamedTemporaryFile("w",encoding="utf8",dir=directory,delete=False) as out:
        json.dump(data,out,ensure_ascii=False)
    # These files contain only aggregate rankings. TT uses a separate unprivileged reader.
    os.chmod(out.name,0o644)
    os.replace(out.name,directory/(lang+".json"))
    return len(ranked)

def due(platform,lang):
    try:
        previous=json.loads((CACHE/platform/(lang+".json")).read_text(encoding="utf8"))
        return (time.time()-previous['refreshed']>=PERIOD[platform] or
                time.time()-previous['as_of']>TTL[platform] or previous['geo']!=LOCALES[lang]['geo'])
    except (OSError,ValueError,KeyError,TypeError):
        return True

def refresh(platform,langs):
    want=[lang for lang in langs if due(platform,lang)]
    if not want:
        return
    observed=engagement(platform) if platform in ("fb","x") else {}
    count=0
    failures=[]
    with requests.Session() as session:
        session.headers.update({"User-Agent":"Mozilla/5.0 (compatible; DramaWave/1.0)"})
        for lang in want:
            info=LOCALES[lang]
            if platform=="tt" and info["geo"] not in TT_MARKETS:
                continue
            try:
                if platform=="fb":
                    src,stamp,rows="fb_published_views_7d",time.time(),observed.get(lang,[])
                elif platform=="youtube":
                    src,stamp,rows=yt(session,lang,info)
                elif platform=="tt":
                    src,stamp,rows=tt_data(get(session,TT_URL+info["slug"]+"/"))
                else:
                    try:
                        src,stamp,rows=x_data(get(session,X_URL+info["slug"]+"/"))
                        if not rows:
                            raise ValueError("no recent chart")
                    except (requests.RequestException, ValueError):
                        if not observed.get(lang):
                            raise
                        src,stamp,rows="x_published_views_7d",time.time(),observed[lang]
                    else:
                        if observed.get(lang):
                            rows.extend((word,min(0.99,score/10000)) for word,score in observed[lang])
                            src+="+x_published_views_7d"
                n=save(platform,lang,src,stamp,rows)
                count+=1
                LOG.info("%s %s %s saved=%d",platform,lang,src,n)
            except Exception as exc:
                status=getattr(getattr(exc,"response",None),"status_code",None)
                failures.append(lang+":"+str(status or (str(exc)[:35] if type(exc)==ValueError else type(exc).__name__)))
                if platform=="youtube" and status==429:
                    break
            if platform!="fb":
                time.sleep(1.1)
    print(platform,"saved",count,"of",len(want),"unavailable",",".join(failures),flush=True)

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--langs",nargs="+",choices=list(LOCALES),default=list(LOCALES))
    p.add_argument("--platforms",nargs="+",choices=list(TTL),default=list(TTL))
    args=p.parse_args()
    logging.basicConfig(level=logging.INFO)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda platform:refresh(platform,args.langs),args.platforms))
