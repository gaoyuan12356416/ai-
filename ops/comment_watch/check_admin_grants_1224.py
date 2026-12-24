"""Three one-time 360-Mobimagic Page assignments. No batch activation."""
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import closing

import ads_grants as ads
import grant_913 as g
import grant_rotation as rot
import schedule_913 as q
from engine import BASE, env, source
from fb_targets import TARGETS

# (backend administrator, credential record, Page). Never choose a replacement
# sender or move a rejected request to another identity.
PLAN = {'913': ('241', '172', '1332413036629072'),
        '1': ('296', '200', '1332431506620860'),
        '248': ('343', '219', '1332758926588154')}
TAG = 'admin-assignment-20261224'
BLOCKED_AT = 1798040182


def check_scope(s, actor, now):
    writer, key, page = PLAN[actor]
    job = s['jobs'][page]
    marker = g.read(q.MARKER)
    g.require(s['phase'] == 'cooldown' and s['blocked_at'] == marker['at'] == BLOCKED_AT
              and marker['reason'] == s['reason'] == 'graph_400_368_1390008'
              and now < s['next'] and not q.PAUSE.exists(), 'schedule_changed')
    g.require(writer not in s.get('holds', {}) and writer not in TARGETS
              and page not in {h['page'] for h in s.get('holds', {}).values()},
              'held_writer_or_page')
    g.require(page in rot.validate_scope(s) and page in s['ad_scope']['shared']
              and job['status'] == 'ready' and not job.get('error')
              and job['kind'] == 'owned_pages' and job['due'] <= now, 'page_changed')
    g.require(not q.previous(page) and actor not in s.get(TAG, {}), 'already_attempted')
    with q.AUDIT.open() as audit:
        for line in audit:
            entry = json.loads(line)
            if entry.get('event') in ('intent', 'response'):
                g.require(entry.get('page') != page, 'earlier_attempt')


def writer_record(actor):
    writer, key, page = PLAN[actor]
    # All selectors below are decimal constants from PLAN.
    sql = f"""SET SESSION MAX_EXECUTION_TIME=8000; START TRANSACTION READ ONLY;
        SELECT @@read_only;
        SELECT i.user_id,i.facebookUserID,HEX(i.accessToken)
          FROM kunlunads_dev.ads_facebook_info i
         WHERE i.id={key} AND i.user_id={writer} AND TRIM(i.accessToken)<>''
           AND NOT EXISTS (SELECT 1 FROM kunlunads_dev.ads_facebook_page_post p
                 WHERE p.page_id='{page}' AND p.fb_user_id=i.facebookUserID AND p.status=1);
        COMMIT;"""
    proc = subprocess.run(['/usr/bin/mysql','--protocol=tcp','-h',env['FB_AUTO_MYSQL_HOST'],
                           '-P',env['FB_AUTO_MYSQL_PORT'],'-u',env['FB_AUTO_MYSQL_USER'],
                           '-N','-B','--connect-timeout=6'], input=sql.encode(), capture_output=True,
                          env={'MYSQL_PWD':env['FB_AUTO_MYSQL_PASSWORD']}, timeout=22)
    rows = proc.stdout.decode().splitlines()
    g.require(not proc.returncode and len(rows)==2 and rows[0]=='1','writer_missing_or_disabled')
    alias, graph, secret = rows[1].split('\t')
    g.require(alias == writer and graph.isdecimal() and graph not in
              {t.graph for t in TARGETS.values()} | {'122104698489533334'}, 'writer_identity')
    return alias, graph, bytes.fromhex(secret).decode()


def connect(gs, actor):
    writer, key, page = PLAN[actor]
    target = TARGETS[actor]
    disabled = set()
    rows = g.fetch(disabled, rotate=True, actors={actor})
    g.require((target.graph,page) not in disabled and rows[target.info][:2] == (actor,target.graph)
              and rows['76'][:2] == ('97','122104698489533334'), 'recipient_or_review_identity')
    record = writer_record(actor)
    gs.readers = (key, '76')
    for k, row in ((key, record), ('76', rows['76'])):
        gs[k] = g.validate((k, row))[1]
        perms = gs[k].api('me/permissions',limit=200)['data']
        g.require(any(p['permission']=='business_management' and p['status']=='granted'
                      for p in perms), 'missing_business_management')
    memberships = gs[key].api('me/business_users',fields='id,business,role',limit=200)['data']
    g.require(any(x.get('business',{}).get('id') == g.BM and x.get('role')=='ADMIN'
                  for x in memberships), 'not_360_admin')
    gs[target.info] = token = g.Graph(rows[target.info][2])
    selected = rot.check_member(token, actor)
    if actor=='913':
        data = token.api('debug_token',input_token=rows[target.info][2])['data']
        selected = rot.selected_pages(data,target.graph)
    gs.selections[actor] = selected
    g.require(gs.covers(actor,page), 'page_not_selected')
    return record[1]


def live_ids(page):
    with closing(source(BASE/'fb'/'events.sqlite3')) as db:
        row = db.execute('select status,position from accounts where id=?',(page,)).fetchone()
        g.require(row and row[0] == 'missing_pages_read_user_content'
                  and json.loads(row[1]).get('scope') == 'ai', 'social_scope_changed')
    ids = q.inventory()[0].get(page)
    g.require(ids and ads.posts(page) and ads.missing(page), 'no_current_posts_or_already_readable')
    return ids


def preflight(gs, actor):
    writer, key, page = PLAN[actor]
    t = TARGETS[actor]
    g.require(gs[key].pages(g.BM+'/owned_pages',page), 'not_owned')
    g.require(g.pair(gs,page,t.member)==[], 'existing_assignment')
    ids = live_ids(page)
    try:
        g.comments(gs[t.info],page,ids[:3])
    except g.Failure as exc:
        # A missing Page credential or a definite permission refusal is expected.
        g.require(str(exc) in ('no_page_token','graph_400_100_33','graph_400_100_0',
                  'graph_400_10_0','graph_403_10_0','graph_400_200_0','graph_403_200_0'),
                  str(exc))
        return ids, str(exc)
    raise g.Failure('already_readable')


def backup(actor, before):
    path = BASE/'backup'/(TAG+'-'+actor+'-'+str(g.ts()))
    path.mkdir(mode=0o700)
    for f in (q.STATE, q.MARKER, q.PUBLIC, rot.SCOPE, q.AUDIT):
        shutil.copy2(f, path/f.name)
    g.atomic(path/'before.json', before)
    print('backup',path,flush=True)


def submit(s, gs, actor, ids, prior, writer_graph):
    writer, key, page = PLAN[actor]
    target = TARGETS[actor]
    job = s['jobs'][page]
    g.require(ids == live_ids(page) and g.pair(gs,page,target.member)==[], 'preflight_changed')
    g.require(s==g.read(q.STATE), 'state_changed')
    check_scope(s,actor,g.ts())
    g.require(g.ts()-s['last_write'] >= q.GAP, 'spacing')
    entry = dict(page=page,business=g.BM,source='owned_pages',system_user=target.member,
                 operator=actor,graph_user=target.graph,writer=writer,writer_graph=writer_graph,
                 before=[],desired=g.tasks_for([]),trial=TAG,recovery_probe=False,
                 before_read=prior,result='intent',at=g.ts())
    backup(actor,entry)
    path = g.RECEIPTS/(page+'.json')
    s.setdefault(TAG,{})[actor] = page
    s['last_write'] = entry['at']
    job['operator'] = actor
    q.update(job,'pending',q.REVIEW_DELAY,'intent')
    g.atomic(path,entry)
    q.log('intent',page=page,receipt=entry)
    q.save(s)
    try:
        ok = g.assign(gs[key],page,entry['desired'],target.member)
        entry['result'] = 'accepted' if ok else 'unknown'
    except g.Failure as exc:
        entry['result'] = str(exc)
        if hasattr(exc,'retry_after'):
            entry['retry_after'] = exc.retry_after
    g.atomic(path,entry)
    q.log('response',page=page,result=entry['result'])
    code = entry['result']
    if q.is_limit(code):
        q.update(job,'review',q.COLD,code)
        q.stop_for(s,code,entry.get('retry_after',0))
        return
    if code.startswith(('graph_400_','graph_403_','graph_401_')):
        q.update(job,'review',q.REVIEW_DELAY,code)
    else:
        q.update(job,'pending',q.REVIEW_DELAY,'readback_pending')
    q.save(s)
    time.sleep(2)
    q.check_result(gs,page,entry,job,ids)
    if not q.verified(entry) and code.startswith(('graph_400_','graph_403_','graph_401_')):
        q.update(job,'review',q.REVIEW_DELAY,code)
    q.save(s)


def run(actor, apply=False):
    s = g.read(q.STATE)
    writer, key, page = PLAN[actor]
    check_scope(s, actor, g.ts())
    gs = rot.Sessions()
    try:
        writer_graph = connect(gs, actor)
        ids, prior = preflight(gs, actor)
        print('check',writer,actor,page,len(ids),prior,flush=True)
        if apply:
            submit(s,gs,actor,ids,prior,writer_graph)
    except g.Failure as exc:
        if apply and q.is_limit(str(exc)):
            q.stop_for(s,str(exc),getattr(exc,'retry_after',0))
        raise
    finally:
        for client in gs.values():
            client.c.close()
        if apply and s.get(TAG,{}).get(actor)==page:
            if g.read(q.STATE) != s:
                q.save(s)
            r = q.previous(page)
            print(json.dumps({k:r.get(k) for k in ('writer','operator','page','at','result',
                  'confirmed','observed','verified_at','probe','retry_after')}),flush=True)
            try:
                ads.report(s)
            except Exception as exc:
                print('dashboard',type(exc).__name__,flush=True)


if __name__=='__main__':
    import fcntl
    os.umask(0o077)
    mode, actor = sys.argv[1:]
    g.require(mode in ('check','apply') and actor in PLAN, 'invalid_invocation')
    if mode=='check':
        run(actor)
    else:
        with (g.ROOT/'schedule.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            with g.lock():
                run(actor,True)
