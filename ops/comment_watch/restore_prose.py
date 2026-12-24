"""Undo only confirmed false positives from the initial scan, once. Never replay an unknown unhide."""
from engine import source,ledger,BASE,policy,clock,reason
from facebook import Facebook,credentials,fbcomment,FIELDS
import requests
import sys

def main():
    d=ledger('fb')
    for cid in sys.argv[1:]:
        r=d.execute("select * from events where cid=? and version=2",(cid,)).fetchone()
        if not r or (r['state']!='verified' and r['reason']!='restore_check'):continue
        m=object.__new__(Facebook)
        m.client=requests.Session()
        m.client.trust_env=False
        last='no_permission'
        for token in credentials(r['account']).values():
            try:
                m.client.headers['Authorization']='Bearer '+token
                if m.api("me",fields="id")["id"]!=r["account"]:continue
                t=m.api(cid,fields=FIELDS)
                c=fbcomment(t,r['post'])
                if c.id!=cid or c.key()!=r['fingerprint'] or c.blocked(policy()['domains']):
                    last='changed_or_linked';continue
                if t.get('is_hidden') is True:
                    if t.get('can_hide') is False:continue
                    if not d.execute("""update events set state='restoring',reason='restore_check',
                         updated=? where cid=? and account=? and state='verified'""",(int(clock()),cid,r['account'])).rowcount:
                        last="awaiting_readback";continue
                    m.api(cid,'POST',is_hidden='false')
                x=m.api(cid,fields='id,is_hidden')
                if x.get('id')==cid and x.get('is_hidden') is False:
                    d.execute("""update events set state='skipped',reason='restored_non_link',
                        updated=? where account=? and cid=?""",(int(clock()),r['account'],cid))
                    last='restored_verified'
                    break
            except Exception as e:last=reason(e)
        print(cid,last,flush=True);m.client.close()
    d.close()
def youtube_restore(ids):
    from youtube import YouTube,inventory,ytcomment
    d=ledger('youtube')
    inv,_=inventory()
    for cid in ids:
        r=d.execute("select * from events where cid=? and version=2",(cid,)).fetchone()
        if not r or (r['state'] not in ('verified','accepted') and r['reason']!='restore_check'):continue
        if r['account'] not in inv or r['post'] not in inv[r['account']].posts:continue
        m=YouTube('youtube',r['account'],policy())
        try:
            m.info=inv[r['account']];m.login()
            j=m.api('commentThreads',part='snippet,replies',videoId=r['post'],moderationStatus='heldForReview',maxResults=100,textFormat='plainText')
            for th in j.get('items',[]):
                sp=th['snippet']
                if sp['channelId']!=r['account'] or sp['videoId']!=r['post']:continue
                for item in [sp['topLevelComment']]+th.get('replies',{}).get('comments',[]):
                    if item['id']!=cid or item['snippet'].get('moderationStatus')!='heldForReview':continue
                    c=ytcomment(item,r['post'])
                    if c.key()!=r['fingerprint'] or c.blocked(policy()['domains']):continue
                    if d.execute("""update events set state='restoring',reason='restore_check',updated=?
                          where account=? and cid=? and state in ('verified','accepted')""",(int(clock()),r['account'],cid)).rowcount:
                        m.api("comments/setModerationStatus","POST",id=cid,moderationStatus="published")
            item=m.api('comments',part='snippet',id=cid,textFormat='plainText')
            if any(t['id']==cid and ytcomment(t,r['post']).key()==r['fingerprint'] for t in item.get('items',[])):
                if d.execute("""update events set state='skipped',reason='restored_non_link',updated=?
                       where account=? and cid=? and reason='restore_check'""",(int(clock()),r['account'],cid)).rowcount:
                    print(cid,'restored_verified',flush=True)
        except Exception as e:print(cid,reason(e),flush=True)
        finally:m.client.close();m.db.close()
    d.close()

if __name__=='__main__':
    if sys.argv[1]=='youtube':youtube_restore(sys.argv[2:])
    else:main()
