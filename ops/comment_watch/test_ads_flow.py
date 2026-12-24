import json
from unittest.mock import patch
import unittest
from contextlib import closing
import engine
import review
import ads_source as src
import ads_worker as worker
import ads_web as web
import test_ads

class Workflow(test_ads.Fixture):
    def setUp(self):
        super().setUp()
        self.put(self.rows)
        src.map_rows(self.db,self.db.execute('select * from ads').fetchall(),self.story(),'')
        self.page='45678'
        self.post='45678_67890'
        self.obj={'id':'67890_98765','created_time':100,'message':'watch t.me/test',
                  'is_hidden':False,'from':{'id':'99999'},'can_hide':True}
        self.w=worker.AdPage('fb',self.page,engine.policy())
        self.addCleanup(self.w.db.close)
        self.addCleanup(self.w.client.close)
        self.w.creds={'one':'fake'}
        self.w.pos['operator']='one'
        self.w.valid_posts=set()
        self.w.start_at=src.NOW()
        self.w.since=0
        self.calls=[]
        self.w.api=self.api

    def api(self,path,method='GET',**kw):
        if path=='me':return {'id':self.page}
        if path==self.post+'/comments':
            return {'data':[dict(self.obj)]}
        self.assertEqual(path,self.obj['id'])
        if method=='POST':
            self.calls.append(kw['is_hidden'])
            self.obj['is_hidden']=kw['is_hidden']=='true'
            return {'success':True}
        return dict(self.obj)

    def scan(self,pager=False):
        self.w.items=list(self.db.execute('select * from posts'))
        c={'data':[self.obj]}
        if pager:c={'data':[], 'paging':{'next':'never-follow','cursors':{'after':'next'}}}
        self.w.batch={self.post:{'id':self.post,'from':{'id':self.page},
            'is_published':False,'comments':c}}
        self.w.scan()

    def test_history_replies_dedupe_restore(self):
        self.obj['parent']={'id':'67890_100'}
        self.scan(True)
        self.scan()
        self.assertEqual(self.calls,['true'])
        activity=web.activity(self.db,'1479','12345','verified',1)
        self.assertEqual(activity['total'],1)
        row=activity['rows'][0]
        self.assertEqual(len(row['ads']),2)
        self.assertEqual(web.enqueue(row,{'user_id':9})[0],202)
        self.assertEqual(web.enqueue(row,{'user_id':9})[0],202)
        job=review.claim(self.db,'fb')
        with patch.object(worker.facebook,'credentials',return_value={'one':'fake'}), \
            patch.object(worker.AdPage,'api',self.api):
            review.finish_one(self.db,job,'fb',worker.AdPage,{self.page:None})
        self.assertEqual(self.calls,['true','false'])
        self.assertEqual(web.enqueue(row,{'user_id':9})[0],409)
        self.scan()
        self.assertEqual(self.calls,['true','false'])
        self.assertEqual(web.snapshot(self.db)['1479']['events'],{'restored':1})
        self.assertFalse(web.payload(False,{}).get('activity'))
        self.obj['message']='another t.me/change'
        self.scan()
        self.assertEqual(self.calls,['true','false','true'])

    def test_owner_allowed_and_mismatch(self):
        self.obj['message']='https://news.own.com/links'
        self.scan()
        self.obj.update(message='https://t.me/x')
        self.obj['from']['id']=self.page
        self.scan()
        self.assertEqual(self.calls,[])
        self.assertEqual(web.snapshot(self.db)['1479']['events'],{'own_comment':1})
        self.obj['from']['id']='12345'
        self.obj['id']='67890_123'
        self.db.execute("update ads set error='mapping_changed'")
        self.scan()
        self.assertEqual(self.calls,[])

    def test_uncertain(self):
        def unknown(c):
            self.calls.append('unknown')
            raise engine.Fault('ReadTimeout',True)
        self.w.hide=unknown
        self.scan()
        self.db.execute("update events set check_at=0")
        self.scan()
        self.w.reconcile()
        self.assertEqual(self.calls,['unknown'])
        self.assertEqual(self.db.execute('select state from events').fetchone()[0],'pending')
        self.obj['is_hidden']=True
        self.db.execute("update events set check_at=0")
        self.w.reconcile()
        self.assertEqual(self.db.execute('select state from events').fetchone()[0],'verified')

    def test_share_card_and_dry(self):
        self.obj.update(message='',attachment={'type':'share','title':'card','url':'https://l.facebook.com/l.php?u=https%3A%2F%2Fwa.me%2F1234'})
        self.w.dry=True
        self.scan()
        self.assertFalse(self.calls)
        self.w.dry=False
        self.scan()
        self.assertEqual(web.activity(self.db,'1479','','',1)['rows'][0]['card']['url'],'https://wa.me/1234')
        self.assertFalse(web.activity(self.db,'979','','',1)['rows'])

    def test_operator_hidden_on_second_read(self):
        self.obj['from']['id']=self.page
        def redact(path,method='GET',**kw):
            t=self.api(path,method,**kw)
            t.pop('from',None)
            return t
        self.w.api=redact
        self.scan()
        self.assertFalse(self.calls)
        self.assertEqual(web.snapshot(self.db)['1479']['events'],{'own_comment':1})

    def test_large_grant_does_not_starve_other_pages(self):
        self.db.execute("update posts set due=?", (src.NOW()-5,))
        self.db.executemany("insert into posts(post,page,through,priority,due) values (?,?,?,?,1)",
                            [(f'11111_{10000+i}','11111',src.day(),1) for i in range(5930)])
        self.db.execute("""insert into ads(aid,brand,acct,operator,day,cost,page,post,checked)
            values ('76543','1479','act_1234','17',?,5,'66666','66666_77777',?)""",(src.day(),src.NOW()))
        self.db.execute("""insert into posts(post,page,through,priority,due)
            values ('66666_77777','66666',?,5,1)""",(src.day(),))
        chosen=worker.due(self.db,{'11111'},2,dry=True)
        self.assertEqual(list(chosen),['66666',self.page])

    def test_product_queue(self):
        self.db.execute("update posts set due=0")
        self.db.execute("""insert into ads(aid,brand,acct,operator,day,cost,page,post,checked)
            values ('76543','979','act_1234','17',?,5,'66666','66666_77777',?)""",(src.day(),src.NOW()))
        self.db.execute("""insert into posts(post,page,through,priority,due)
            values ('66666_77777','66666',?,5,?)""",(src.day(),src.NOW()))
        chosen=worker.due(self.db,{},1,preferred=worker.smaller_queue(self.db))
        self.assertEqual(list(chosen),['66666'])
        pending=worker.due(self.db,chosen,1,preferred=worker.smaller_queue(self.db))
        self.assertEqual(list(pending),[self.page])
