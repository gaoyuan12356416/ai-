"""Refresh one proven, never-claimed Shorts fallback. No posting or retry code."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys

from deploy import checked, require, ROOT, FOLDER, pool
sys.path.insert(0,str(ROOT))
from features.youtube_auto_publish import shorts_copy, shorts_preflight as gate
from features.youtube_auto_publish.templates import render

DB=pool.shorts.DB.resolve()
DRAFT=FOLDER/'draft.json'
BEFORE=FOLDER/'copy-before.json'


def save_new(file,data):
    with file.open('x',encoding='utf-8') as out:
        json.dump(data,out,ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())


def inspect(c,d,a):
    l=c.execute('SELECT * FROM drama_youtube_publish WHERE id=?',(a.ledger,)).fetchone()
    require(l and l['source_material_id']==a.material and l['channel_id']==a.channel and
            l['workflow']=='reviewed_thumbnail' and l['production_template']=='shorts_180_v1'
            and l['thumbnail_status']=='skipped' and not any(l[k] for k in (
                'approved_cover_path','approved_cover_sha256','publish_at','video_attempt_count','lease_owner',
                'lease_generation','video_id','next_byte','source_sha256','source_size','production_input_sha256',
                'resumable_session_uri','unknown_outcome','pipeline_dispatch_key')), 'Not a pristine automatic Short')
    key='youtube:publish:'+str(a.ledger)
    require(d.execute('SELECT source_key FROM pipeline_job WHERE id=?',(a.job,)).fetchone()[0]==key
            and gate.rejection(d,a.ledger)=='youtube_approved_cover_invalid','Check dispatch evidence')
    for name in ('pipeline_youtube_operation','pipeline_youtube_claim','pipeline_youtube_checkpoint'):
        require(not c.execute('SELECT 1 FROM '+name+' WHERE source_key=?',(key,)).fetchone(),'Native claim exists')
    require(not c.execute("""SELECT 1 FROM drama_youtube_publish_event WHERE task_id=?
            AND NOT ((phase='enqueue' AND outcome='accepted') OR
                     (phase='preflight' AND outcome='failed' AND safe_detail='youtube_approved_cover_invalid'))""",
            (a.ledger,)).fetchone(),'Already acted on')
    require(c.execute("""SELECT COUNT(*) FROM drama_youtube_publish WHERE source_material_id=?
            OR (channel_id=? AND title LIKE ?)""",(a.material,a.channel,'【'+a.code+'】%')).fetchone()[0]==1,
            'Check related publication')
    task=l['preparation_id']
    p=c.execute('SELECT * FROM youtube_auto_preparation WHERE id=?',(task,)).fetchone()
    j=c.execute("""SELECT j.*,k.code,r.config FROM youtube_shorts_job j JOIN youtube_shorts_code k
        ON j.task_id=k.task_id AND j.material_id=k.material_id AND k.channel_id=j.channel_id
        AND k.content_id=j.content_id JOIN youtube_shorts_run r ON j.run_id=r.id
        WHERE j.task_id=? AND k.ledger_id=? AND k.long_url<>''""",(task,a.ledger)).fetchone()
    b=json.loads(p['body'])
    cfg=json.loads(j['config'])
    require(p['state']=='uploading' and not p['lease_token'] and b['publish_id']==a.ledger and
            j['material_id']==a.material and j['channel_id']==a.channel and j['content_id']==l['content_id'] and
            j['code']==a.code and j['state']=='queued' and b['shorts']==dict(code=a.code,task_id=task)
            and cfg['ai_copy']=='general' and cfg['cover_mode']=='auto' and j['language']==a.language and
            str(b['material']['id'])==a.material,'Preparation identity changed')
    current=json.loads(j['copy'])
    require(l['title']==b['title']==b['title_template']==current['title'] and
            l['description_template']==l['description_rendered']==b['description_template']==b['description']==current['description'],
            'Copy changed')
    return l,j,b,cfg


def action(a):
    if a.mode!='draft':
        checked('apply',a.commit)
    else:
        require(pool.run('git','-C',ROOT,'rev-parse','HEAD')==a.commit,'Check source')
    write=a.mode in ('apply','restore-copy')
    c=sqlite3.connect(DB.as_uri()+('?mode=rw' if write else '?mode=ro'),uri=True,timeout=4)
    c.row_factory=sqlite3.Row
    with c,gate.dispatch_db() as d:
        if write:
            c.execute('BEGIN IMMEDIATE')
        l,j,b,cfg=inspect(c,d,a)
        task=b['id']
        material=b['material']
        original=shorts_copy.texts(cfg,a.code,material)
        if a.mode in ('draft','apply'):
            require(all(b[k]==original[k] for k in ('title','description')) and
                    '备用文案' in j['reason'],'Original fallback no longer present')
        if a.mode=='draft':
            data=shorts_copy.generate(cfg,a.code,material,j['language'])
            require(data['source']=='ai','No AI draft: '+str(data.get('error','')))
            require(data['title']!=original['title'] and data['description']!=original['description'],'Unchanged copy')
            for k in ('title','description'):
                require(render(data[k],material,k)==data[k] and data[k].count(a.code)==1,'Bad rendered copy')
            save_new(DRAFT,dict(task=task,ledger=a.ledger,copy=data))
            print(json.dumps(data,ensure_ascii=False))
            return
        draft=json.loads(DRAFT.read_text())
        require(draft['task']==task and draft['ledger']==a.ledger,'Wrong draft')
        if l['status']=='queued' and a.mode=='apply':
            require(gate.settle(c,d,a.ledger),'Unsafe transition')
            l=c.execute('SELECT * FROM drama_youtube_publish WHERE id=?',(a.ledger,)).fetchone()
        require(l['status']==l['video_state']=='failed' and l['error_code']=='youtube_approved_cover_invalid',
                'Check rejected stage')
        if a.mode=='apply':
            save_new(BEFORE,dict(task=task,reason=j['reason'],copy=j['copy'],revision=b.get('title_revision')))
            new=draft['copy']
            require(new.get('source')=='ai' and new['title'].startswith('【'+a.code+'】 ') and
                    new['description'].startswith('🔍 【'+a.code+'】\n'),'Draft code mismatch')
            b['title_revision']=b.get('title_revision',0)+1
            reason='AI 生成文案'
        else:
            require(json.loads(j['copy'])==draft['copy'],'Draft changed since update')
            if a.mode=='verify':
                print(json.dumps(dict(ledger=a.ledger,task=task,code=a.code,source='ai',state=l['status'],
                    attempts=l['video_attempt_count'],retry_requested=False,video_id=l['video_id'],
                    title=b['title'],description=b['description']),ensure_ascii=False))
                return
            saved=json.loads(BEFORE.read_text())
            require(saved['task']==task,'Backup mismatch')
            new=json.loads(saved['copy'])
            reason=saved['reason']
            if saved['revision'] is None:
                b.pop('title_revision',None)
            else:
                b['title_revision']=saved['revision']
        now=gate.utc_now()
        # Like a reviewed title edit, retain the immutable submitted request and request_sha.
        for k in ('title','description'):
            b[k]=b[k+'_template']=render(new[k],material,k)
        b['updated_at']=now
        c.execute("""UPDATE drama_youtube_publish SET title=?,description_template=?,description_rendered=?,
            updated_at_utc=? WHERE id=?""",(b['title'],b['description'],b['description'],now,a.ledger))
        c.execute('UPDATE youtube_auto_preparation SET body=?,updated_at=? WHERE id=?',
                  (json.dumps(b,ensure_ascii=False,sort_keys=True,separators=(',',':')),now,task))
        c.execute('UPDATE youtube_shorts_job SET copy=?,reason=? WHERE task_id=?',
                  (json.dumps(new,ensure_ascii=False,sort_keys=True,separators=(',',':')),reason,task))
        inspect(c,d,a)
    print(a.mode,'completed, remains failed without upload or retry',a.ledger)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=('draft','apply','verify','restore-copy'))
    parser.add_argument('commit')
    for name in ('ledger','job','material','channel','code','language'):
        parser.add_argument('--'+name,required=True,type=int if name in ('ledger','job') else str)
    fd=os.open(FOLDER,os.O_RDONLY)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    action(parser.parse_args())
