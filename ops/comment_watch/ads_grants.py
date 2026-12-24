"""Extend the existing FB grant queue only for the requested ad Page snapshot."""
from collections import Counter
from contextlib import closing
import sqlite3

import ads_source
import engine
import grant_913 as g
import grant_rotation as rotation
import facebook

LEDGER=engine.BASE/'fb-ads/fb/events.sqlite3'


def queue_rescan(page,log):
    # Move only unread, permission-denied stories into the existing worker's next
    # selection. It still enforces the active advertising window and ownership.
    try:
        with closing(sqlite3.connect('file:'+str(LEDGER)+'?mode=rw',uri=True,
                                     timeout=3,isolation_level=None)) as db:
            changed=db.execute("""update posts set due=1 where page=? and through>=?
                and ok=0 and cursor='' and due>1 and error in
                ('missing_pages_read_user_content','no_page_authorization','http_400:190','http_401:190')
                and exists (select 1 from ads a where a.post=posts.post and a.page=posts.page
                    and a.brand in ('1479','979') and a.error='' and a.day>=? and a.checked>=?)""",
                (page,ads_source.day(3),ads_source.day(3),g.ts()-86400)).rowcount
        log('ad_rescan_queued',page=page,posts=changed)
    except Exception as exc:
        log('ad_rescan_deferred',page=page,error=type(exc).__name__)


def posts(page):
    """Use only current unambiguous ad stories, never a general Page feed."""
    with closing(engine.source(LEDGER)) as db:
        start=ads_source.day(3)
        return tuple(r[0] for r in db.execute("""select p.post from posts p
            where p.page=? and p.through>=? and exists (
              select 1 from ads a where a.post=p.post and a.page=p.page
              and a.brand in ('1479','979') and a.error='' and a.day>=? and a.checked>=?)
            order by p.priority desc,p.post limit 5""",(page,start,start,g.ts()-86400))
            if r[0].startswith(page+'_') and ads_source.ID.fullmatch(r[0][len(page)+1:]))


def readable(page):
    with closing(engine.source(LEDGER)) as db:
        return bool(db.execute("select 1 from posts where page=? and ok>=? limit 1",
                               (page,g.ts()-86400)).fetchone())


def missing(page):
    with closing(engine.source(LEDGER)) as db:
        row=db.execute("select status from accounts where id=?",(page,)).fetchone()
        if not row or row[0] not in rotation.NEEDS:return False
        return not readable(page)


def enroll(state,previous,kind_for=None):
    original=rotation.validate_scope(state)
    g.require('ad_scope' not in state and state.get('mode')=='ai','already_enrolled')
    with closing(engine.source(LEDGER)) as db,closing(engine.source(engine.BASE/'fb/events.sqlite3')) as social:
        # A failure of one post cannot request new permissions on a Page that
        # is already reading ad comments or whose social profile reads successfully.
        rows=db.execute("""select c.id,c.status,max(p.ok) from accounts c
             join posts p on p.page=c.id where c.status!='ok' and p.through>=?
             group by c.id""",(ads_source.day(3),)).fetchall()
        shared=[]
        extra=[]
        for p,status,ok in rows:
            if not ads_source.ID.fullmatch(p) or ok>=g.ts()-86400:continue
            if status not in rotation.NEEDS and not (p in original and status=='http_400:10'):continue
            if p in original:
                shared.append(p)
                continue
            social_row=social.execute("select status from accounts where id=?",(p,)).fetchone()
            if social_row and social_row[0]=='ok':continue
            if not posts(p):continue
            r=previous(p)
            job=dict(kind='',status='ready',due=0,priority=0)
            if r:
                # Existing or uncertain assignments must stay on the original recipient.
                job.update(status='revoked' if r.get('revoked') else 'pending',operator=rotation.owner(r))
            elif kind_for:
                job['kind']=kind_for(p)
                if not job['kind']:job.update(status='outside',due=g.ts()+86400)
            extra.append(p)
            state['jobs'][p]=job
    state['ad_scope']=dict(shared=sorted(shared),extra=sorted(extra),
                           digest=rotation.fingerprint(extra),created=g.ts())
    rotation.validate_scope(state)
    return len(extra),len(shared)


def added(state,page):
    return page in state.get('ad_scope',{}).get('extra',())


def comments(target,page,ids):
    token=g.Graph(g.page_token(target,page))
    try:
        g.require(token.api('me',fields='id').get('id')==page,'page_mismatch')
        for pid in ids:
            g.require(pid.startswith(page+'_') and ads_source.ID.fullmatch(pid[len(page)+1:]),'post_mismatch')
            try:
                obj=token.api(pid,fields='id,from{id},is_published')
                if (obj.get('id')!=pid or (obj.get('from') or {}).get('id')!=page or
                        type(obj.get('is_published'))!=bool):continue
                result=token.api(pid+'/comments',fields=facebook.FIELDS+',from{id}',filter='stream',limit=5)
                items=result.get('data')
                g.require(isinstance(items,list),'no_comment_response')
                return dict(posts=1,comments=len(items),with_text=sum(bool(x.get('message')) for x in items),
                            can_hide=sum(x.get('can_hide') is True for x in items),read_ok=True,scope='fb_ads',post=pid)
            except g.Failure as exc:
                if str(exc) not in ('graph_400_100_33','graph_400_33_0','graph_400_10_0'):raise
        raise g.Failure('no_readable_ad_post')
    finally:token.c.close()


def status(state):
    scope=state['ad_scope']
    return dict(enrolled=scope['created'],extra=len(scope['extra']),shared=len(scope['shared']),
                counts=dict(Counter(state['jobs'][p]['status'] for p in scope['shared']+scope['extra'])),
                phase=state['phase'],next=state['next'],reason=state.get('reason',''),
                **(rotation.summary(state) if state.get('team') else {}))


def report(state):
    # Grant visibility on the standalone dashboard is best-effort. No access
    # to BM secrets, Page IDs or personal credentials is needed by the web app.
    with closing(sqlite3.connect('file:'+str(LEDGER)+'?mode=rw',uri=True,timeout=3,isolation_level=None)) as db:
        ads_source.state(db,'grants',status(state))
