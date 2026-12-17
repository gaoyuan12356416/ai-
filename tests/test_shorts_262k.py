"""Offline checks. Never send to a provider, dispatch queue, or YouTube."""
import json
import os
import sqlite3
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from features.youtube_auto_publish import shorts_copy as copy, shorts_preflight as preflight, shorts_store
try:
    from . import test_shorts_workflow as fixtures
except ImportError:
    import test_shorts_workflow as fixtures


CFG = dict(title_template='{name}',caption_template='{desc}',ai_copy='general')
MATERIAL = dict(id='42',macro_name='ชื่อเดิม',macro_desc='เรื่องเดิม')
DRAFT = dict(id='shorts',question='ถ้าเป็นคุณล่ะ?',tags=['ละครสั้น','รักแท้'],keywords=['ละครสั้น','ความรัก'])


class Copy(unittest.TestCase):
    def test_new_copy_and_protected_code(self):
        with patch.object(copy.subprocess,'run',return_value=Mock(stdout=json.dumps(DRAFT))) as run:
            data=copy.generate(CFG,'262K',MATERIAL,'th')
        self.assertEqual(data['source'],'ai')
        self.assertEqual(data['title'],'【262K】👈The Key To Full Series Right Here!')
        self.assertTrue(data['description'].startswith('🔍 【262K】\n\n💬 ถ้าเป็นคุณล่ะ?\n\n▶️'))
        self.assertNotIn(MATERIAL['macro_desc'],data['description'])
        self.assertEqual(data['description'].count('262K'),2)
        self.assertNotIn('#Shorts',data['description'])
        request=json.loads(run.call_args.kwargs['input'])
        self.assertEqual((request['id'],request['language']),('shorts','th'))
        self.assertNotIn('262K',str(request))

    def test_one_correction_for_invalid_output(self):
        for invalid in ({},dict(DRAFT,id='bad'),dict(DRAFT,question='ก'*201),
                        dict(DRAFT,question='【1234】'),dict(DRAFT,question='Hi 262K'),
                        dict(DRAFT,question='HTTPS://example.org'),dict(DRAFT,question='Synopsis\nQuestion?')):
            with self.subTest(invalid=invalid),patch.object(copy,'_draft',side_effect=[invalid,DRAFT]) as draft:
                self.assertEqual(copy.generate(CFG,'262K',MATERIAL,'th')['source'],'ai')
                self.assertEqual(draft.call_count,2)

    def test_fixed_title_and_no_intro_for_old_templates_and_drafts(self):
        old = dict(CFG, title_template='{name}',caption_template='【{code}】\n{desc}\n#Shorts')
        stale = dict(DRAFT,title='former title',hook='former hook',description='former intro')
        with patch.object(copy,'_draft',side_effect=[stale, {'error':'provider'}]):
            for result in [copy.generate(old,'3ZDU',MATERIAL,'th'),
                           copy.generate(old,'3ZDU',MATERIAL,'th'),
                           copy.generate(dict(old,ai_copy='no'),'3ZDU',MATERIAL,'th'),
                           copy.texts(old,'3ZDU',MATERIAL,preview=True,language='th')]:
                self.assertEqual(result['title'],'【3ZDU】👈The Key To Full Series Right Here!')
                blocks=result['description'].split('\n\n')
                self.assertEqual(len(blocks),4)
                self.assertEqual(blocks[0],'🔍 【3ZDU】')
                self.assertTrue(blocks[1].startswith('💬 '))
                self.assertIn('③ กรอกรหัส 3ZDU',blocks[2])
                self.assertTrue(blocks[3].startswith('#'))
                self.assertNotIn(MATERIAL['macro_desc'],result['description'])
                self.assertNotIn('former',result['description'])
                self.assertNotIn('#Shorts',result['description'])
                self.assertTrue(result['tags'])

    def test_sanitized_fallback_and_explicit_template(self):
        with patch.object(copy.subprocess,'run',side_effect=subprocess.TimeoutExpired('secret',135)) as draft:
            with self.assertLogs(copy.LOG,level='WARNING') as logs:
                data=copy.generate(CFG,'262K',MATERIAL,'th')
            self.assertEqual(data['source'],'fallback')
            self.assertEqual(data['error'],'timeout')
            self.assertNotIn('secret',str(logs.output)+str(data))
            self.assertEqual(copy.generate(dict(CFG,ai_copy='no'),'262K',MATERIAL,'th')['source'],'template')
            self.assertEqual(copy.generate(CFG,'262K',{},'th')['error'],'empty')
            self.assertEqual(draft.call_count,1)

    def test_wait_for_short_gate_but_respect_cooldown(self):
        class Deferred(Exception):
            until=0
            reason='spacing'
        provider=SimpleNamespace(provider_gate=SimpleNamespace(Deferred=Deferred))
        def emit(_,request,add,usage):
            add(DRAFT)
        with patch.object(copy.time,'sleep') as wait:
            provider.run_request=Mock(side_effect=[Deferred(),None])
            self.assertEqual(copy._run(provider,'{}')['error'],'format')
            wait.assert_called_once()
            provider.run_request=emit
            self.assertEqual(copy._run(provider,'{}'),DRAFT)
            Deferred.reason='cooldown'
            provider.run_request=Mock(side_effect=Deferred())
            self.assertEqual(copy._run(provider,'{}'),{'error':'busy'})
            provider.run_request.assert_called_once()


class Preflight(unittest.TestCase):
    def setUp(self):
        f=fixtures.Shorts()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f=f
        self.batch=f.run_batch()
        f.one()
        self.db=f.root/'dispatch.sqlite3'
        with f.w.db(True) as c:
            for table in ('pipeline_youtube_claim','pipeline_youtube_operation','pipeline_youtube_checkpoint'):
                c.execute('CREATE TABLE IF NOT EXISTS '+table+'(source_key TEXT)')
            self.task=c.execute('select preparation_id from drama_youtube_publish where id=1').fetchone()[0]
        self.d=sqlite3.connect(self.db)
        self.addCleanup(self.d.close)
        self.d.execute("""CREATE TABLE pipeline_job (id INTEGER,channel TEXT,family TEXT,stage TEXT,source_key TEXT,
                       source_id TEXT,status TEXT,external_intent INTEGER,canonical_receipt TEXT,hold_reason TEXT,
                       generation INTEGER,finished_at TEXT,error_code TEXT)""")
        self.d.execute("""INSERT INTO pipeline_job VALUES(99,'youtube','publish','publish','youtube:publish:1','1',
                       'failed',0,'','',1,'2026-12-16','youtube_approved_cover_invalid')""")
        for name in ('operation','receipt','publication','resource','legacy_resource'):
            self.d.execute('CREATE TABLE pipeline_'+name+'(job_id INTEGER)')
        self.d.commit()
        env=patch.dict(os.environ,PIPELINE_YOUTUBE_DISPATCH_ENABLED='1',PIPELINE_DISPATCH_DB_PATH=str(self.db))
        env.start()
        self.addCleanup(env.stop)

    def test_rejection_requires_explicit_same_task_retry(self):
        f=self.f
        for _ in range(2):
            preflight.reconcile(f.w)
        batch=shorts_store.runs(f.w,f.actor,self.batch['id'])
        self.assertEqual(batch['failed'],1)
        row=next(r for r in batch['rows'] if r.get('task_id')==self.task)
        self.assertIn('未上传',row['reason'])
        self.assertEqual(f.w.get_task(f.actor,self.task)['task']['can_retry'],True)
        with f.w.db() as c:
            self.assertEqual(c.execute("select count(*) from drama_youtube_publish_event where phase='operator_retry'").fetchone()[0],0)
        # Only this explicit call in the throwaway test DB authorizes a retry.
        f.w.retry(f.actor,self.task)
        preflight.reconcile(f.w)
        with f.w.db() as c:
            q=c.execute("select id,status,video_attempt_count,video_id from drama_youtube_publish").fetchall()
            self.assertEqual([tuple(z) for z in q],[(1,'queued',0,'')])
            self.assertEqual(c.execute('select code from youtube_shorts_code').fetchone()[0],row['code'])
            self.assertEqual(c.execute("select count(*) from drama_youtube_publish_event where phase='operator_retry'").fetchone()[0],1)

    def test_do_not_override_ambiguous_or_active_jobs(self):
        for update in ("external_intent=1","status='unknown'","status='running'","canonical_receipt='{}'",
                       "generation=2","hold_reason='waiting'","error_code='other'"):
            self.d.execute('UPDATE pipeline_job SET '+update)
            self.assertIsNone(preflight.rejection(self.d,1))
            self.d.rollback()
        for table in ('operation','receipt','publication','resource','legacy_resource'):
            self.d.execute('INSERT INTO pipeline_'+table+' VALUES(99)')
            self.assertIsNone(preflight.rejection(self.d,1))
            self.d.rollback()
        with self.f.w.db(True) as c:
            for update in ("video_id='existing'","video_attempt_count=1","lease_generation=1",
                           "unknown_outcome=1","production_template='comment_guide'","status='published'"):
                c.execute('SAVEPOINT checking')
                c.execute('UPDATE drama_youtube_publish SET '+update)
                self.assertFalse(preflight.settle(c,self.d,1))
                c.execute('ROLLBACK TO checking')
                c.execute('RELEASE checking')
            c.execute("INSERT INTO pipeline_youtube_claim(source_key) VALUES('youtube:publish:1')")
            self.assertFalse(preflight.settle(c,self.d,1))
