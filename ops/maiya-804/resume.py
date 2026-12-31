"""Resume one failed, unissued dispatch from FB 804 after checking the Page.
Read-only unless --apply is given. Only the regular publisher can issue a post.
"""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import time

CENTRAL = '/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3'
NATIVE = '/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3'
PAGE, MATERIAL = '1352949224579312', '9442251'
JOB, TASK, KEY = 595711, 845034, 'fb:auto:845034'
EVENT = 'authorized_fb_unpublished_recovery'
ERROR = 'coordinator_operation_failed'


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def require(ok, why):
    if not ok:
        raise ValueError(why)


def page_check(task):
    import pymysql
    import requests
    pid = subprocess.check_output(['systemctl','show','fb-auto-post-service.service',
                                   '-p','MainPID','--value'], text=True).strip()
    env = dict(s.split('=',1) for s in Path('/proc',pid,'environ').read_text().split('\0')
               if s.startswith(('FB_AUTO_MYSQL_','FB_GRAPH_API_VERSION=')))
    require((env['FB_AUTO_MYSQL_HOST'],env['FB_AUTO_MYSQL_PORT']) == ('101.32.56.53','63350'), 'wrong_reader')
    with closing(pymysql.connect(host=env['FB_AUTO_MYSQL_HOST'], port=63350,
            user=env['FB_AUTO_MYSQL_USER'], password=env['FB_AUTO_MYSQL_PASSWORD'],
            database=env['FB_AUTO_MYSQL_DATABASE'], connect_timeout=4, read_timeout=8,
            write_timeout=4, autocommit=True)) as db, db.cursor() as q:
        q.execute('SELECT @@read_only')
        require(int(q.fetchone()[0]) == 1, 'not_reader')
        q.execute('START TRANSACTION READ ONLY')
        q.execute("""SELECT /*+ MAX_EXECUTION_TIME(6000) */ page_access_token
            FROM ads_facebook_page_post WHERE page_id=%s AND status<>1
            AND page_access_token<>'' ORDER BY id""",(PAGE,))
        tokens = list(dict.fromkeys(t[0] for t in q.fetchall() if t[0]))
    base = 'https://graph.facebook.com/' + env.get('FB_GRAPH_API_VERSION','v22.0') + '/'
    since = int(datetime.fromisoformat(task['created_at_utc']).timestamp()) - 600
    proof = dict(page=PAGE, since=since, checked={})
    with requests.Session() as s:
        s.trust_env = False
        def get(path, **params):
            r = s.get(base+path, params=params, timeout=(4,14), allow_redirects=False)
            return r.json() if r.status_code == 200 else {}
        for token in tokens:
            s.headers.update(Authorization='Bearer '+token)
            if get('me',fields='id').get('id') == PAGE:
                break
        else:
            raise ValueError('cannot_verify_page')
        # Read a known previous Reel to distinguish empty time ranges from a
        # Page on which historical objects have also become invisible.
        control = get(PAGE+'/video_reels',fields='id,created_time',limit=1).get('data') or []
        require(control and control[0]['id']=='29500220079672585', 'latest_reel_changed')
        proof['prior_reel'] = control[0]['id']
        for edge in ('published_posts','posts','videos','video_reels','scheduled_posts'):
            result = get(PAGE+'/'+edge, fields='id,created_time', since=since, limit=100)
            # No Page activity at all in this incident. A non-empty page needs
            # matching by object/short link before any further decision.
            require(result.get('data') == [] and not result.get('paging',{}).get('next'),
                    edge+'_not_proven_empty')
            proof['checked'][edge] = 0
    return dict(proof, checked_at=utc())


def connect(writable=False):
    mode = '?mode=rw' if writable else '?mode=ro'
    c = sqlite3.connect('file:'+CENTRAL+mode, uri=True, timeout=2, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute('ATTACH DATABASE ? AS fb',('file:'+NATIVE+mode,))
    return c


def inspect(c):
    def one(table, cond, args):
        rows = c.execute('SELECT * FROM '+table+' WHERE '+cond, args).fetchall()
        require(len(rows)==1, table+'_identity')
        return dict(rows[0])
    job = one('pipeline_job','source_key=?',(KEY,))
    t = one('fb.fb_auto_task','id=?',(TASK,))
    l = one('fb.fb_auto_publish_ledger','task_id=?',(TASK,))
    receipt = one('pipeline_delivery','job_id=?',(JOB,))
    native = one('fb.pipeline_fb_claim','source_key=?',(KEY,))
    require((job['id'],job['batch_key'],job['stage'],job['generation'],job['source_status']) ==
            (JOB,'fb:auto:804','publish',19,'failed'), 'job_changed')
    require(not any(job[k] for k in ('canonical_receipt','hold_reason','external_intent'))
            and job['finished_at'] and job['lease_expires_at']<utc(), 'not_settled')
    require((t['run_id'],t['template_id'],t['template_version'],t['attempt_count'],t['video_template'])==
            (804,15,2,1,'original') and not t['lease_owner'] and not t['lease_expires_at_utc'], 'task_changed')
    require(all(o['status']=='failed' and o['error_code']==ERROR for o in (job,t,l)), 'not_same_failure')
    require(all(o['page_id']==PAGE and o['material_id']==MATERIAL and not o['graph_post_id']
                and not o['unknown_outcome'] for o in (t,l)) and not l['definite_attempts'], 'post_or_unknown')
    require(native['generation']==receipt['generation']==19 and not native['receipt_json']
            and receipt['claim_hash']==native['claim_hash']==job['claim_hash']
            and json.loads(receipt['response_json'])=={'accepted':True,'status':'failed'}, 'receipt_changed')
    for table,cond,values in [
        ('pipeline_event','job_id=? AND event_type=?',(JOB,EVENT)),
        ('pipeline_operation','job_id=?',(JOB,)), ('pipeline_checkpoint','job_id=?',(JOB,)),
        ('pipeline_publication','source_key=?',(KEY,)), ('pipeline_receipt','job_id=?',(JOB,)),
        ('pipeline_resource','job_id=?',(JOB,)), ('pipeline_legacy_resource','job_id=?',(JOB,)),
        ('fb.pipeline_fb_operation','source_key=?',(KEY,)), ('fb.pipeline_canonical_hold','source_key=?',(KEY,)),
        ('fb.fb_auto_publish_attempt','task_id=?',(TASK,)),
        ('fb.fb_auto_task','page_id=? AND material_id=? AND id<>?',(PAGE,MATERIAL,TASK)),
        ('fb.fb_video_task','page_id=? AND material_id=?',(PAGE,MATERIAL))]:
        require(not c.execute('SELECT 1 FROM '+table+' WHERE '+cond+' LIMIT 1',values).fetchone(),
                table+'_conflict')
    frozen = json.loads(native['task_json'])
    require(all(t[k] and t[k]==frozen[k] for k in ('page_id','material_id','content_id','short_url',
            'long_url','message_text','source_media_url','prepared_media_url','moboreels_json')), 'content_drift')
    desc = json.loads(native['descriptor_json'])
    require(desc == json.loads(job['payload_json']) and desc['page_id']==PAGE
            and desc['body']==t['message_text'] and desc['body'].count(t['short_url'])==1
            and desc['request']['media_url']==t['source_media_url']==t['prepared_media_url'], 'descriptor_drift')
    return dict(job=job, task=t, ledger=l, claim=native, failure_delivery=receipt)


def digest(state):
    return hashlib.sha256(json.dumps(state,sort_keys=True).encode()).hexdigest()


def resume(c, state, api):
    require(digest(inspect(c)) == digest(state),'state_changed')
    now = utc()
    proof = dict(actor='operator_authorized',source_key=KEY, job_id=JOB, generation=19, attempts=0,
                 previous_error=ERROR, state_sha256=digest(state), page_readback=api, recovered_at=now)
    require(c.execute("""UPDATE fb.fb_auto_task SET status='ready',error_code='',error_message='',
        completed_at_utc='' WHERE id=? AND status='failed' AND unknown_outcome=0 AND graph_post_id=''""",
        (TASK,)).rowcount == 1, 'native_changed')
    require(c.execute("""UPDATE pipeline_job SET status='queued',source_status='ready',
        node_id='',worker_id='',claim_hash='',lease_expires_at='',error_code='',error_message='',
        started_at='',finished_at='',updated_at=? WHERE id=? AND status='failed' AND generation=19
        AND external_intent=0""",(now,JOB)).rowcount == 1, 'coordinator_changed')
    c.execute('INSERT INTO pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,?,?,?)',
              (JOB,EVENT,json.dumps(proof,sort_keys=True),now))


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--apply',metavar='EXPECTED_DIGEST')
    args=p.parse_args()
    with closing(connect()) as c:
        c.execute('BEGIN')
        state=inspect(c)
    fingerprint=digest(state)
    print('task',TASK,'dispatch',JOB,'digest',fingerprint,flush=True)
    if args.apply:
        require(args.apply==fingerprint,'reviewed_state_changed')
    api=page_check(state['task'])
    print('Graph',json.dumps(api,sort_keys=True),flush=True)
    if not args.apply:
        return
    folder=Path(__file__).resolve().parent
    os.umask(0o077)
    with (folder/('before-'+str(time.time_ns())+'.json')).open('x') as out:
        json.dump(dict(state=state,api=api,sha256=fingerprint),out,sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    # No network calls or copying large databases under the write locks.
    with closing(connect(True)) as c:
        c.execute('BEGIN IMMEDIATE')
        resume(c,state,api)
        c.commit()
    print('queued original',TASK,JOB)


if __name__=='__main__':
    main()
