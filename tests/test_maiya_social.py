from pathlib import Path
import json
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'features'))
from clip_batches import netshort_social as ns, netshort_targets as targets
from clip_batches.netshort_x import metadata
from clip_batches.store import Store
from ai_video_editing.runtime import Fault

MID='4567'
CID='1808055875428081665'
ACTOR=dict(tenant_key='tenant',user_id='1',admin=False)
MEDIA=dict(task='at_'+'a'*32,cid=CID,material_id=MID,language='en',series_code='N003',
           duration_ms=1160900,url='https://cdn.example.org/a.mp4',sha256='a'*64,cover='https://example.org/a.jpg',
           description='Story',title='A',tags=['Modern Romance','Female'])
DEST=dict(id='123',external='1111111111111111111',name='Example',comment=True)


class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db', Mock())
        with self.store.db(True) as db:
            db.execute("insert into batches values('b','[]','{}','{}','0','o','d','t')")
            db.execute("insert into targets(id,batch,target) values('t','b','{}')")
            db.execute("insert into outputs(id,target,output,intake) values(?,'t','{}','sent')",(MEDIA['task'],))
        self.body=dict(lane='x',task=MEDIA['task'],target='123',external=DEST['external'],channel='channel',
                       fields=dict(body='One story.'))
        self.ports=Mock(return_value=dict(items=[DEST],labels=[]))
        for key,value in [('material',Mock(return_value=MEDIA)),('channels',lambda:['channel'])]:
            p=patch.object(ns,key,value)
            p.start()
            self.addCleanup(p.stop)
        p=patch.object(targets,'discover',self.ports)
        p.start()
        self.addCleanup(p.stop)

    def call(self,action,**updates):
        return ns.api(self.store,ACTOR,action,dict(self.body,**updates),'session')

    def test_no_post_paths_and_scope(self):
        with patch.object(targets,'local_api') as rpc:
            for action in ('dispatch','submit','schedule','publish'):
                with self.assertRaises(Fault):self.call(action)
            self.assertFalse(self.call('options')['drafts'])
            d=self.call('save',planned='2099-10-25T17:35')
            self.assertEqual(d['state'],'draft')
            self.assertIn(ns.MARK,d['payload']['copy']['body'])
            self.assertEqual(d['payload']['app_id'],3731)
            self.assertEqual(d['payload']['content_id'],CID)
            self.assertFalse(ns.saved(self.store,dict(ACTOR,user_id='2'),MEDIA,'x'))
            with self.assertRaises(Fault):self.call('save')
            self.ports.return_value['items']=[]
            with self.assertRaises(Fault):self.call('link',version=1)
            rpc.assert_not_called()

    def test_link_precision_idempotency_and_unknown(self):
        payload=ns.parameters(MEDIA,'x',DEST,'channel')
        self.assertNotEqual(payload['requestId'],ns.parameters(MEDIA,'fb',DEST,'channel')['requestId'])
        with patch.object(targets,'local_api',return_value=dict(payload,state='unknown')) as port:
            with self.assertRaises(Fault):self.call('link')
            self.assertEqual(port.call_args.args[1],'/api/netshort/links')
            port.return_value=dict(payload,state='succeeded',linkId='2'*19,shortLinkUrl='https://dms.netshortpay.com/api/base/n/q123test')
            d=self.call('link')
            self.assertEqual(d['link']['id'],'2'*19)
            self.assertRegex(d['link']['url'], r'^https://ai\.yingliangads\.com/n/[\w-]{16}$')
            self.assertEqual(d['payload']['copy']['body'],d['link']['url']+'\nOne story.')
            self.assertEqual(port.call_args_list[0],port.call_args_list[1])
            self.call('link',version=1)
            self.assertEqual(port.call_count,2)
            port.return_value.update(subId='999')
            with self.assertRaises(Fault):ns.link('session',payload)

    def test_language_and_comments(self):
        fields={'title':'She knows','description':'Why now?','comment':'Watch the rest.'}
        with patch.object(targets,'local_api',return_value=dict(channels=[
            dict(DEST,channel_id='YT',eligible=True,language='en',comment_eligible=False),
            dict(DEST,channel_id='FR',eligible=True,language='fr'),dict(DEST,channel_id='NO',eligible=False,language='en')])):
            row,=targets.youtube_targets(None,ACTOR,MEDIA,'session')['items']
            self.assertEqual(row['external'],'YT')
            self.assertFalse(row['comment'])
            d=ns.compose(MEDIA,'youtube',row,fields,'')
            self.assertFalse(d['copy']['comment'])
            self.assertEqual(d['cover'],MEDIA['cover'])
            plain=dict(title='She knows',description='Why now?')
            self.assertEqual(ns.compose(MEDIA,'youtube',row,plain,'')['copy']['comment'],'')
            with self.assertRaises(Fault):
                ns.compose(MEDIA,'youtube',dict(row,comment=True),plain,'')
        titles=[dict(title=t,zh='房间') for t in ('Her room','Their secret','Her decision')]
        with patch.object(ns,'model_json',return_value=dict(fields,titles=titles,tags=['Drama','FirstLove','Lost'])):
            d=self.call('generate',lane='youtube')
            self.assertIn(ns.MARK,d['payload']['copy']['comment'])
            self.assertEqual(len(d['titles']),3)
            self.assertEqual(d['fields']['title'],'Her room')
            self.assertTrue(d['payload']['copy']['description'].splitlines()[0].endswith(ns.MARK))
        self.assertEqual(self.call('save',lane='fb')['payload']['platform'],'fb')

    def test_unsafe_copy_and_missing_destination(self):
        for wrong in ['DramaWave','MoboReels','Go to https://wrong.example.org','{{url}}','a'*260]:
            with self.assertRaises(Fault):self.call('save',fields={'body':wrong})
        with self.assertRaises(Fault):self.call('save',external='mismatched')
        with self.assertRaises(Fault):self.call('save',planned='2000-01-01T08:00')
        with self.assertRaises(Fault):self.call('save',group_id='other')

    def test_no_private_or_cross_account_fallback(self):
        payload=ns.parameters(MEDIA,'x',DEST,'channel')
        result=dict(payload,state='succeeded',linkId='9',linkUrl='https://cps.videocps.com/l/s?subId=123')
        with patch.object(targets,'local_api',return_value=result):
            with self.assertRaises(Fault):self.call('link')
            self.assertFalse(ns.saved(self.store,ACTOR,MEDIA,'x'))
            result.update(requestId='other',shortLinkUrl='https://dms.netshortpay.com/api/base/n/example')
            with self.assertRaises(Fault):self.call('link')
        self.assertFalse(ns.saved(self.store,ACTOR,MEDIA,'x'))

    def test_tags(self):
        tax=SimpleNamespace(TAG_THEME={'love_after_vows':'marital'},UNKNOWN='?',AUDIENCES={'female':'女性','?':'未标注'},THEMES={'marital':'婚恋'})
        self.assertEqual(metadata(['Love After Marriage'],tax)['audience'],'?')
        self.assertEqual(metadata(['Female','Love After Marriage'],tax)['labels'],['女性','婚恋'])
