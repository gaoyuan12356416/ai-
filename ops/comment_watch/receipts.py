"""Refresh only read-side evidence. Never send, retry or reverse a moderation request."""
from collections import Counter,defaultdict
from engine import BASE,ledger,source,policy,clock,reason,Comment
from youtube import YouTube,inventory
from backfill import RUN
import sys,time

def visible_from_other_channel(t,r):
    s=t.get("snippet",{})
    return (t.get('id')==r['cid'] and s.get('videoId',r['post'])==r['post'] and
            s.get('channelId',r['account'])==r['account'] and s.get('parentId',r['parent'])==r['parent'] and
            (s.get('authorChannelId') or {}).get("value")==r['account'])

def reconcile():
    db=ledger('youtube')
    inv,_=inventory()
    counters=Counter()
    def record(r,state,note):
        changed=db.execute("""update events set state=?,reason=?,updated=? where account=? and cid=?
              and state in ('accepted','pending') and fingerprint=?""",
              (state,note,int(clock()),r['account'],r['cid'],r['fingerprint'])).rowcount
        if changed:counters[note or state]+=1
    clients={}
    def client(a):
        if a not in clients:
            m=YouTube('youtube',a,policy(),True);m.info=inv[a];m.login()
            clients[a]=m
        return clients[a]
    try:
        pending={r['cid']:r for r in db.execute("""select * from events where state in ('pending','accepted')
           and reason!='awaiting_receipt' and updated<=?""",(int(clock())-20,))
           if r["account"] in inv and r["post"] in inv[r["account"]].posts}
        # Public view through a different managed channel, not the author’s private view.
        owners=sorted({r['account'] for r in pending.values()})
        if len(owners)==1:
            owners.extend(r[0] for r in db.execute("select id from accounts where status='ok' and id<>? limit 3",(owners[0],)) if r[0] in inv)
        for a in owners:
            ids=[cid for cid,row in pending.items() if row['account']!=a]
            if not ids:continue
            try:m=client(a)
            except Exception as e:counters[reason(e)]+=1;continue
            for i in range(0,len(ids),50):
                try:
                    j=m.api('comments',part='snippet',id=','.join(ids[i:i+50]),textFormat='plainText')
                    for t in j.get('items',[]):
                        r=pending.get(t['id'])
                        if not r or not visible_from_other_channel(t,r):continue
                        record(r,'skipped','owner_reply_public' if r['parent'] else 'own_first_preserved')
                        pending.pop(t['id'])
                except Exception as e:counters[reason(e)]+=1
            if len(clients)>=2:break
        for r in pending.values():
            try:
                m=client(r['account'])
                c=Comment(r['cid'],r['published'],'',r['post'],r['parent'])
                if m.confirm(c):record(r,'verified','')
                else:counters['unresolved']+=1
            except Exception as e:counters[reason(e)]+=1
    finally:
        for m in clients.values():m.db.close();m.client.close()
        db.close()
    print('verified by readback',dict(counters),flush=True)

def fb_recheck():
    from facebook import Facebook,credentials
    import requests
    db=ledger("fb")
    rows=db.execute("""select account,cid from events where state in ('pending','accepted')
         and updated<? and reason!='awaiting_receipt'""",(int(clock())-30,)).fetchall()
    done=0
    for a in {r['account'] for r in rows}:
        m=object.__new__(Facebook)
        m.client=requests.Session();m.client.trust_env=False
        ids={r['cid'] for r in rows if r['account']==a}
        try:
            for tok in credentials(a).values():
                m.client.headers['Authorization']='Bearer '+tok
                try:
                    if m.api("me",fields='id')['id']!=a:continue
                    for cid in list(ids):
                        t=m.api(cid,fields="id,is_hidden")
                        if t.get('id')==cid and t.get('is_hidden') is True:
                            done+=db.execute("""update events set state='verified',reason='',updated=?
                                  where account=? and cid=? and state in ('accepted','pending')""",(int(clock()),a,cid)).rowcount
                            ids.remove(cid)
                    if not ids:break
                except Exception:continue
        except Exception as e:print(reason(e))
        finally:m.client.close()
    print("fb readback",done,"of",len(rows),flush=True)
    db.close()

if __name__=='__main__':
    if sys.argv[1:]==['fb']:fb_recheck()
    else:reconcile()
