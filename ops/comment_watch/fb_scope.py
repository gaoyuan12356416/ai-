"""Only the AI backend's own confirmed publication receipts confer scan scope."""
from collections import defaultdict
from contextlib import closing
import re
from engine import env, source

ID=re.compile(r"[0-9]{4,28}")
CHUNK=40

def receipts():
    by_page=defaultdict(dict)
    with closing(source(env["FB_AUTO_POST_DB_PATH"])) as db:
        db.execute("begin")
        removed={str(r[0]) for r in db.execute("""select page_id from fb_video_page where deleted<>0
            except select page_id from fb_video_page where deleted=0""")}
        for table in ("fb_auto_task","fb_video_task"):
            for p,v in db.execute("select page_id,graph_post_id from "+table+
                                  " where status='published' and graph_post_id<>'' order by rowid desc"):
                p,v=str(p),str(v)
                if p in removed or not ID.fullmatch(p):continue
                if ID.fullmatch(v) or (v.startswith(p+"_") and ID.fullmatch(v[len(p)+1:])):
                    by_page[p][v]=None
    return {p:tuple(ids) for p,ids in by_page.items()}

def post_ids(page,ids,read):
    # Numeric Graph receipts are video IDs, not the numeric suffix of a Page post.
    # Validate each response against both the requested video and its publishing Page.
    mapped={}
    for i in range(0,len(ids),CHUNK):
        chunk=ids[i:i+CHUNK]
        videos=[v for v in chunk if ID.fullmatch(v)]
        rows=read(videos,"id,from{id},published,post_id") if videos else {}
        for v in chunk:
            if v.startswith(page+"_") and ID.fullmatch(v[len(page)+1:]):
                mapped[v]=None
                continue
            obj=rows.get(v) or {}
            post=str(obj.get("post_id") or "")
            if (obj.get("id")==v and (obj.get("from") or {}).get("id")==page and
                obj.get("published") is True and ID.fullmatch(post)):
                mapped[page+"_"+post]=None
    return tuple(mapped)
