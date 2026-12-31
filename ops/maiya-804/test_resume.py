"""Only in-memory rows, no Graph requests."""
import json
import sqlite3
import unittest
import resume as r


class Recovery(unittest.TestCase):
    def setUp(self):
        c=self.db=sqlite3.connect(':memory:',isolation_level=None)
        self.addCleanup(c.close)
        c.row_factory=sqlite3.Row
        c.execute("ATTACH ':memory:' AS fb")
        def table(name,**row):
            c.execute('CREATE TABLE '+name+' ('+','.join(row)+')')
            c.execute('INSERT INTO '+name+' VALUES ('+','.join('?'*len(row))+')',list(row.values()))
        def empty(name, cols):
            c.execute('CREATE TABLE '+name+' ('+cols+')')
        self.table=table
        for name in ('operation','receipt','checkpoint','resource','legacy_resource'):
            empty('pipeline_'+name,'job_id')
        empty('pipeline_event','job_id,event_type,details_json,created_at')
        empty('pipeline_publication','source_key')
        empty('fb.pipeline_fb_operation','source_key')
        empty('fb.pipeline_canonical_hold','source_key')
        empty('fb.fb_auto_publish_attempt','task_id')
        empty('fb.fb_video_task','page_id,material_id')
        failed=dict(status='failed',error_code=r.ERROR, error_message='err')
        item=dict(failed,page_id=r.PAGE,material_id=r.MATERIAL,unknown_outcome=0,graph_post_id='')
        task=dict(item,id=r.TASK,template_id=15,template_version=2,attempt_count=1,run_id=804,video_template='original',
                  lease_owner='',lease_expires_at_utc='',short_url='short',message_text='short body',long_url='long',
                  source_media_url='media',content_id='cid',prepared_media_url='media',moboreels_json='data',completed_at_utc='end')
        desc=json.dumps(dict(page_id=r.PAGE,body='short body',request=dict(media_url='media')))
        table('fb.fb_auto_task',**task)
        table('fb.fb_auto_publish_ledger',task_id=r.TASK,definite_attempts=0,**item)
        table('pipeline_job',id=r.JOB,source_key=r.KEY,source_status='failed',stage='publish',batch_key='fb:auto:804',
              generation=19,worker_id='w',node_id='n',started_at='ts',finished_at='ts',updated_at='ts',claim_hash='claim',
              external_intent=0,hold_reason='',canonical_receipt='',lease_expires_at='2020',payload_json=desc,**failed)
        table('pipeline_delivery',job_id=r.JOB,generation=19,claim_hash='claim',response_json='{"accepted":true,"status":"failed"}')
        table('fb.pipeline_fb_claim',source_key=r.KEY,generation=19,claim_hash='claim',receipt_json='',
              task_json=json.dumps(task),descriptor_json=desc)
        self.state=r.inspect(c)

    def test_resume_once_keeping_original(self):
        c=self.db
        r.resume(c,self.state,{})
        row=dict(c.execute('select * from fb.fb_auto_task').fetchone())
        self.assertEqual(row,dict(self.state['task'],status='ready',error_code='',error_message='',completed_at_utc=''))
        self.assertEqual(dict(c.execute('select * from fb.fb_auto_publish_ledger').fetchone()),self.state['ledger'])
        self.assertEqual(dict(c.execute('select * from pipeline_delivery').fetchone()),self.state['failure_delivery'])
        self.assertEqual(c.execute('select status from pipeline_job').fetchone()[0],'queued')
        with self.assertRaises(ValueError):
            r.resume(c,self.state,{})

    def test_fail_closed(self):
        c=self.db
        for sql in ("UPDATE pipeline_job SET external_intent=1",
                    "INSERT INTO pipeline_operation VALUES (595711)",
                    "UPDATE fb.fb_auto_task SET unknown_outcome=1",
                    "UPDATE fb.fb_auto_task SET message_text='other'",
                    "UPDATE fb.fb_auto_publish_ledger SET graph_post_id='123'",
                    "INSERT INTO fb.fb_auto_publish_attempt VALUES(845034)",
                    "INSERT INTO fb.pipeline_fb_operation VALUES('fb:auto:845034')",
                    "INSERT INTO pipeline_event VALUES(595711,'authorized_fb_unpublished_recovery','','')"):
            with self.subTest(sql=sql):
                c.execute('BEGIN')
                c.execute(sql)
                with self.assertRaises(ValueError):
                    r.resume(c,self.state,{})
                c.rollback()


if __name__=='__main__':
    unittest.main()
