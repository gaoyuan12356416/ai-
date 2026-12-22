"""One-off 2026-12-22 receiver comparison. Not loaded by either worker or timer."""
from contextlib import closing
from pathlib import Path
import json
import os
import shutil
import sys

import facebook as fb
import grant_913 as g
import grant_rotation as rotation
import schedule_913 as queue
from engine import BASE,source
from fb_targets import TARGETS

# Pin this request to the previous refusal. A different or renewed block
# invalidates it. No automatic retry or alternate writer is permitted.
ORIGINAL=1797845671
END=1797955200  # 2026-12-23 00:00 Asia/Shanghai

class Comparison:
    def __init__(self,actor,page,tasks):
        self.actor,self.page,self.tasks=actor,page,tasks

    def check(self,state,page,tasks):
        g.require(page==self.page and self.actor in ('9','1') and tasks==self.tasks and
                  'MODERATE' not in tasks and queue.previous(page) is None,'changed_assignment')
        mark=g.read(queue.MARKER)
        now=g.ts()
        g.require(not queue.PAUSE.exists() and state['phase']=='cooldown' and
                  state['blocked_at']==mark['at']==ORIGINAL and mark['reason']=='graph_400_368_1390008'
                  and now>=ORIGINAL+max(queue.GAP,mark.get('after',0)) and
                  now<min(END,state['next']) and now-state['last_write']>=queue.GAP,'hold_changed')
        trials=state.get('member_trials',{})
        g.require(self.actor not in trials and page not in trials.values(),'already_attempted')
        if self.actor=='1':
            previous=queue.previous(trials['9']) if '9' in trials else None
            # A Page-token failure for 9 does not change the confirmed BM grant.
            g.require(previous and previous.get('operator')=='9' and previous.get('comparison')
                      and previous.get('writer')=='1' and previous.get('result')=='accepted'
                      and previous.get('confirmed') and not previous.get('revoked')
                      and 'MODERATE' in previous['desired'] and
                      set(previous['desired'])<=set(previous['observed']),'first_not_verified')

def one(actor,page):
    state=g.read(queue.STATE)
    g.require(state.get('mode')=='ai' and actor in ('9','1') and
              page in rotation.validate_scope(state) and state['jobs'][page]['status']=='ready',
              'not_scheduled')
    Comparison(actor,page,[]).check(state,page,[])
    disabled=set()
    gs={}
    try:
        gs=rotation.connect(disabled)
        t=TARGETS[actor]
        g.require(actor in gs.actors and (t.graph,page) not in disabled,'unavailable')
        if actor=='1':
            first=state['member_trials']['9']
            g.require('MODERATE' in g.pair(gs,first,TARGETS['9'].member),'first_changed')
        with closing(source(BASE/'fb'/'events.sqlite3')) as d:
            live=fb.inventory()[0]
            g.require(live.get(page) and d.execute('select status from accounts where id=?',(page,)).fetchone()[0]
                      =='missing_pages_read_user_content','not_missing')
            g.require(queue.kind_for(gs,page,'owned_pages')=='owned_pages','not_owned')
            before=g.pair(gs,page,t.member)
            trial=Comparison(actor,page,before)
            trial.check(state,page,before)
            g.require(g.read(queue.STATE)==state and page in rotation.validate_scope(state) and
                      fb.inventory()[0].get(page)==live[page],'scope_changed')
            backup=BASE/'backup'/('member-check-'+str(g.ts())+'-'+actor)
            backup.mkdir(mode=0o700)
            for f in (queue.STATE,queue.MARKER,queue.PUBLIC,rotation.SCOPE):
                shutil.copy2(f,backup/f.name)
            g.atomic(backup/'before.json',dict(writer='1',recipient=actor,page=page,tasks=before,
                                               scope=state['scope'],at=g.ts(),post_count=len(live[page])))
            print('snapshot',backup,'writer 1','recipient',actor,'page',page,'before',before,flush=True)
            try:
                sent=queue.process(state,gs,d,live,disabled,page,True,comparison=trial)
            except g.Failure as exc:
                receipt=queue.previous(page)
                if not (str(exc)=='graph_400_100_0' and receipt and receipt['result']=='accepted'
                        and receipt.get('confirmed') and receipt['operator']==actor):raise
                sent=True
                print('comment_read_pending',str(exc),flush=True)
            g.require(sent,'not_sent')
    except g.Failure as exc:
        if queue.is_limit(str(exc)):queue.stop_for(state,str(exc),getattr(exc,'retry_after',0))
        raise
    finally:
        for graph in gs.values():graph.c.close()
        if state.get('member_trials',{}).get(actor)==page:queue.save(state)
    receipt=queue.previous(page)
    print(json.dumps({k:receipt.get(k) for k in ('result','confirmed','observed','verified_at','probe')}),
          'phase',state['phase'],'next',state['next'],flush=True)

if __name__=='__main__':
    import fcntl
    os.umask(0o077)
    actor,page=sys.argv[1:]
    with (g.ROOT/'schedule.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with g.lock():one(actor,page)
