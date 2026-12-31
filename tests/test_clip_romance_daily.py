"""End-to-end isolated schedule, intake review and two independent delivery ledgers."""
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'features'))
from ai_video_editing import runtime
from clip_batches import netshort, recut, recut_publish as pub, romance_daily as daily, romance_review
from clip_batches.sources import Sources
from clip_batches.store import Store, TZ, normalize


def plan(product=3214):
    return dict(name="Daily test", catalog=daily.PRODUCTS[product], product_id=product, free_only=product==2373,
                style="dw_romance", mode="independent", intake="auto", distribution="total", languages=[],
                max_materials=3, enabled=True, min_seconds=60, max_seconds=130, destination_versions=dict(fb=2,x=2),
                recut=dict(source=daily.SOURCE,scheduled=True,time="00:00",targets=[dict(channel=k,template="55") for k in ("x","fb")]))


class TestDaily(TestCase):
    def setUp(self):
        self.today = datetime.now(TZ).date()
        self.actor = dict(name="editor", user_id="u",tenant_key="t",admin=True)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        src = Sources(SimpleNamespace(platform=SimpleNamespace(DB_NAME="fake")))
        src.products = lambda actor: [dict(id=k,name=v) for k,v in daily.PRODUCTS.items()]
        self.store = Store(Path(temp.name)/"queue",src)
        for mod, key, fn in [
            (pub,"actor_for",lambda *args:self.actor),
            (pub,"templates",lambda *args,**kw:[dict(id='55',name="dest",version=2,capacity=1,minimum=60,maximum=120)]),
        ]:
            patcher = mock.patch.object(mod,key,fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_automatic_scope(self):
        for invalid in [dict(plan(),recut={}),dict(plan(2373),free_only=False),dict(plan(),max_materials=0),
                        dict(plan(),intake="review"),dict(plan(),recut=dict(plan()['recut'],copies=-1))]:
            with self.assertRaises(runtime.Fault):
                normalize(invalid)
        cfg = self.store.save(self.actor,plan())
        with self.assertRaises(runtime.Fault):
            self.store.preview(self.actor,dict(template_id=cfg["id"],version=1))
        with self.assertRaises(runtime.Fault):
            self.store.save(dict(self.actor,user_id='other',admin=True),dict(cfg,destination_versions=dict(x=2,fb=2)))
        with self.assertRaises(runtime.Fault):
            self.store.save(self.actor,dict(cfg,destination_versions=dict(x=1,fb=2)))
        with self.assertRaises(runtime.Fault):
            self.store.save(self.actor,dict(plan(2373),recut=dict(plan(2373)['recut'],targets=[dict(channel='tt',template='55')])))

    def test_switch_product_checks_mapping_rights_and_frozen_batches(self):
        cfg = self.store.save(self.actor,plan(2373))
        for pid in (3642,3360,3214,1479,3731,2373):
            raw = dict(plan(pid),id=cfg['id'],version=cfg['version'],free_only=True)
            other = 'moboreels' if raw['catalog']=='dramawave' else 'dramawave'
            with self.assertRaises(runtime.Fault):
                self.store.save(self.actor,dict(raw,catalog=other))
            with mock.patch.object(self.store.sources,'products',return_value=[]),self.assertRaises(runtime.Fault):
                self.store.save(self.actor,raw)
            old,cfg = cfg,self.store.save(self.actor,raw)
            self.assertEqual((cfg['product_id'],cfg['catalog']),(pid,daily.PRODUCTS[pid]))
            self.assertFalse(daily.matches(cfg,old))
            self.assertFalse(daily.matches(cfg,old,dict(channel='fb',template='55')))
        with self.assertRaises(runtime.Fault):
            normalize(dict(plan(3731),free_only=False))

    def test_switched_netshort_uses_its_localized_free_catalog_and_permissions(self):
        path = self.store.path.parent/'netshort.sqlite3'
        conn = sqlite3.connect(path)
        conn.execute('create table catalog(story_id text,language text,status int,data text)')
        for i,(lang,status,free) in enumerate([('en_US',1,3),('es_ES',1,3),('en_US',0,2),('en_US',1,1)],1):
            r=dict(language=lang,shortPlayId=str(i),shortPlayLibraryRemark='NS'+str(i),status=status,
                   free_chapter_count=free,shortPlayName='Forbidden love')
            conn.execute('insert into catalog values(?,?,?,?)',(str(i),lang,status,json.dumps(r)))
        conn.commit()
        conn.close()
        prior=self.store.save(self.actor,plan(2373))
        cfg=self.store.save(self.actor,dict(plan(3731),id=prior['id'],version=prior['version'],free_only=True,
            languages=['en'],recut=dict(source=daily.SOURCE,scheduled=True,time='11:05',targets=[])))
        with mock.patch.object(netshort,'authorize',side_effect=runtime.Fault('perm','denied',403)), self.assertRaises(runtime.Fault):
            daily.scheduled(self.store,self.actor,cfg,self.today,1,'11:05')
        with mock.patch.object(netshort,'authorize',return_value=self.actor) as auth, mock.patch.object(
                netshort,'library',return_value=netshort.Library(path,None)):
            bid=daily.scheduled(self.store,self.actor,cfg,self.today,1,'11:05')['id']
            auth.assert_called_once()
            with self.store.db() as db:
                targets=[json.loads(v[0]) for v in db.execute('select target from targets where batch=?',(bid,))]
            self.assertEqual([(v['catalog'],v['input_id'],v['content_id'],v['episodes']) for v in targets],
                             [('netshort','NS1','1',[1,2,3])])
            self.assertEqual(daily.choose(self.store,cfg,self.today,'11:45')[0],[])

    def edit(self, old, **changes):
        req = dict(old, destination_versions=dict(x=2,fb=2,tt=2))
        req['recut'] = dict(old['recut'],**changes)
        if 'targets' in changes:
            req['recut'].update(channel='',template='')
        return self.store.save(self.actor,req)

    def test_two_times_separate_budgets_and_replacement(self):
        data = dict(plan(), max_materials=5)
        data['recut'].update(times=['11:20','16:00'], copies=2,weekdays=[self.today.isoweekday()])
        with mock.patch('clip_batches.store.now',return_value=self.today.isoformat()+' 00:00:00'):
            cfg = self.store.save(self.actor,data)
        self.assertEqual((cfg['recut']['daily'],cfg['default_count']),(5,2))
        rows=[dict(cid=str(i),rid=str(200+i),title='Forbidden love',lang='en') for i in range(20)]
        self.store.sources._lookup=lambda *args:{r['cid']:[dict(cid=r['cid'],title='t',app='a',country='us',
            language=r['lang'],episodes="1,2,3",free=3)] for r in rows}
        at = lambda hour: datetime.combine(self.today,datetime.min.time(),tzinfo=TZ).replace(hour=hour)
        with mock.patch.object(daily,'counts',return_value=({'en':4},{})), mock.patch.object(daily,'catalog_rows',return_value=rows):
            recut.due(self.store,at(10))
            with self.store.db() as db:
                self.assertEqual([t for i,t in daily.slot(db,cfg,self.today)],['11:20','16:00'])
                self.assertFalse(daily.slot(db,cfg,self.today+timedelta(days=1)))
            recut.due(self.store,at(12))
            with self.store.db(True) as db:
                tasks=daily.inventory(db,cfg['id'],self.today.isoformat(),'11:20')
                self.assertEqual([r['requested'] for r in tasks],[2,2,1])
                db.execute("update targets set done=1 where id=?",(tasks[0]['id'],))
                db.execute("insert into outputs(id,target,output,intake) values('m',?,'{}','sent')",(tasks[0]['id'],))
                self.assertEqual([t for i,t in daily.slot(db,cfg,self.today)],['11:20','16:00'])
            recut.due(self.store,at(13))
            recut.due(self.store,at(17))
            recut.due(self.store,at(18))
            with self.store.db() as db:
                for clock in ('11:20','16:00'):
                    actual=daily.inventory(db,cfg['id'],self.today.isoformat(),clock)
                    self.assertEqual(sum(t['reserved'] for t in actual),5)
                self.assertEqual(db.execute("select count(*) from recut_run").fetchone()[0],3)
                self.assertFalse(daily.slot(db,cfg,self.today))
            random=self.edit(cfg,schedule_mode='random',runs_per_day=5)
            self.assertEqual(random['recut_offset'],2)

    def test_platform_edits_and_inflight_bindings(self):
        cfg=self.store.save(self.actor,plan())
        fb,x = dict(channel='fb',template='55'),dict(channel='x',template='55')
        single=self.edit(cfg,targets=[x],time='15:45')
        self.assertEqual(single['recut']['channel'],'x')
        self.assertTrue(daily.matches(single,cfg,x))
        self.assertFalse(daily.matches(single,cfg,fb))
        self.assertTrue(daily.matches(single,cfg))
        with mock.patch.object(pub,'read',return_value=[dict(config_json='{"account_ids":["a"]}')]),mock.patch.object(
                daily.romance_languages,'distribution',return_value=[dict(ja=2,en=1)]) as read:
            self.assertEqual(daily.counts(single)[0],dict(ja=2,en=1))
            read.assert_called_once_with('x',[['a']])
        both=self.edit(single,targets=[fb,x])
        self.assertFalse(daily.matches(both,cfg,fb))
        self.assertTrue(daily.matches(both,cfg,x))
        only=self.edit(both,targets=[],scheduled=False)
        self.assertFalse(only.get('destinations') or only.get('destination'))
        self.assertTrue(daily.counts(only)[0])
        with self.store.db() as db:
            self.assertFalse(daily.slot(db,only,self.today))
        with self.assertRaises(runtime.Fault):
            self.edit(cfg,targets=[x])
        fb_only=self.edit(only,targets=[fb],scheduled=True)
        self.assertEqual(fb_only['recut']['channel'],'fb')
        stopped=self.store.control(self.actor,dict(id=fb_only['id'],version=fb_only['version'],enabled=False))
        started=self.store.control(self.actor,dict(id=stopped['id'],version=stopped['version'],enabled=True))
        self.assertFalse(daily.matches(started,fb_only))

    def test_same_platform_multiple_and_tt(self):
        req=plan()
        req.update(languages=['en','ja'],destination_versions={'fb:55':2,'fb:56':2,'tt:55':2})
        req['recut']['targets']=[dict(channel='fb',template='55'),dict(channel='fb',template='56'),
                                 dict(channel='tt',template='55')]
        with mock.patch.object(pub,'templates',return_value=[dict(id=k,version=2,capacity=5,minimum=1,maximum=130)
                                                            for k in ('55','56')]):
            cfg=self.store.save(self.actor,req)
        data=dict(config_json=json.dumps(dict(account_ids=['a'],group_ids=['b'])),admin=True,uid='u')
        with mock.patch.object(pub,'read',return_value=[data]),mock.patch.object(
             daily.romance_languages,'distribution',side_effect=lambda lane,groups:
                [dict(ja=4),dict(en=3,es=7)] if lane=='fb' else [dict(en=8,es=2)]):
            shared,snaps=daily.counts(cfg)
            self.assertEqual(shared,{'en':3})
            self.assertEqual(snaps['fb'],{'ja':4,'en':3})

    def test_verdict(self):
        valid = dict(adult=True,mutual=True,safe=True,coherent=True,covered=True,reason='主动拉近并回应',movement='draw')
        self.assertTrue(romance_review.approved(valid))
        for k in ('adult','mutual','safe','coherent','covered'):
            self.assertFalse(romance_review.approved(dict(valid,**{k:False})))
        for move in ('kiss','none',''):
            self.assertFalse(romance_review.approved(dict(valid,movement=move)))

    def test_review_keeps_opening_detail_and_whole_film_within_model_limit(self):
        def sheet(path,duration,step,count,directory):
            self.assertTrue((count-1)*step < duration <= count*step)
            if directory.name=='head':
                self.assertEqual(250,step)
            return [directory.name] * ((count+15)//16)

        valid = dict(adult=True,mutual=True,safe=True,coherent=True,covered=True,reason='抱起并回应',movement='shift')
        with mock.patch.object(romance_review.story_scenes,'sheet_files',sheet),mock.patch.object(
                romance_review.story_scenes,'infer',return_value=valid) as infer:
            for length,opening in ((60000,2400),(130000,4200),(130100,20000),(180000,20000)):
                with tempfile.TemporaryDirectory() as tmp:
                    decision = romance_review.inspect('movie',length,opening,Path(tmp))
                self.assertEqual(decision['movement'],'shift')
                images=infer.call_args.args[1]
                self.assertEqual((images[0],images[-1]),('head','body'))
                self.assertLessEqual(len(images),12)

    def test_language_intersection_and_inventory(self):
        with mock.patch('clip_batches.store.now',return_value=self.today.isoformat()+' 00:00:00'):
            cfg = self.store.save(self.actor,plan())
        rows = [dict(cid=str(i),rid=str(100+i),title="Forbidden love",lang=lang)
                for i,lang in enumerate(['en','ja','es','en','en','ja','es'])]
        rows.append(dict(cid="9",rid="109",title="Underage teen forbidden love",lang="en"))
        self.assertNotIn("9",[r['cid'] for r in daily.ranked(rows,self.today,set())['en']])
        self.store.sources._lookup = lambda *args: {r['cid']:[dict(cid=r['cid'],title='t',app='a',country='us',
            language=r['lang'],episodes="1,2,3",free=2)] for r in rows}
        data = dict(config_json=json.dumps(dict(account_ids=["a"],group_ids=["b"])),admin=True,uid="u")
        counts = lambda lane,_:[dict(en=6,ja=5,es=2,**({"de":10} if lane=="x" else {"fr":12}))]
        with mock.patch.object(pub,'read',return_value=[data]),mock.patch.object(
                daily.romance_languages,'distribution',counts), mock.patch.object(daily,'catalog_rows',return_value=rows):
            self.assertEqual(set(daily.counts(cfg)[0]),{'en','ja','es'})
            recut.due(self.store,datetime.now(TZ))
            with self.store.db(True) as db:
                old=daily.inventory(db,cfg['id'],self.today.isoformat())
                self.assertEqual([v["lang"] for v in old],["en","ja","es"])
                self.assertFalse(daily.slot(db,cfg,self.today))
                # One rejected file may be replaced. One unresolved upload keeps its slot.
                db.execute("update targets set done=1 where id in (?,?)",(old[0]["id"],old[1]["id"]))
                for n,k in enumerate(('rejected','sent')):
                    db.execute("insert into outputs(id,target,output,intake) values(?,?,?,?)",
                               (str(n),old[n]["id"],"{}",k))
            recut.due(self.store,datetime.now(TZ))
            recut.due(self.store,datetime.now(TZ))
            with self.store.db() as db:
                cur=daily.inventory(db,cfg['id'],self.today.isoformat())
                self.assertEqual((len(cur),len({v["rid"] for v in cur}),daily.remaining(cur,cfg['recut']['daily'])),(4,4,0))
                self.assertFalse(daily.slot(db,cfg,self.today))
            recut.history(self.store,runtime.owner(self.actor),dict(languages=[],recut=dict(
                resource_days=5,parent_days=5)),self.today)

    def test_changed_targets_do_not_redirect_queued_cuts(self):
        cfg=self.store.save(self.actor,plan())
        pick=dict(key='one',id='123',language='en',content_id='345',title='Drama',episodes=[1,2],
                  count=1,catalog=cfg["catalog"],source_key="src",error="")
        with mock.patch.object(daily,'choose',return_value=([pick],dict(day=self.today.isoformat()))):
            bid=daily.scheduled(self.store,self.actor,cfg,self.today,1,'00:00')['id']
        edited=self.edit(cfg,targets=[dict(channel='x',template='55'),dict(channel='tt',template='55')])
        with self.store.db() as db:
            row=db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r join batches b
                            on b.id=r.bid join templates t on t.id=r.template where r.bid=?""",(bid,)).fetchone()
        with mock.patch.object(recut,'eligible',return_value=([['808','345']],0,0)),mock.patch.object(
                pub,'submit',return_value=dict(run_id='one')) as send:
            recut.handoff(self.store,row)
            recut.handoff(self.store,row)
            self.assertEqual([c.args[2] for c in send.call_args_list],['x'])
        with self.store.db() as db:
            self.assertEqual([(v['channel'],v['state']) for v in recut.deliveries(db,bid)],
                             [('x','已提交'),('fb','已跳过')])
        self.assertEqual(edited['version'],2)

    def test_each_lane_once_and_no_replay_on_unknown(self):
        for product,prefix in ((2373,"clipauto_"),(3214,"dwcut_")):
            cfg = self.store.save(self.actor,plan(product))
            item = dict(key="k",id="123",language="en",content_id="345",title="Drama",episodes=[1,2],
                        count=1,catalog=cfg["catalog"],source_key="src",error="")
            with mock.patch.object(daily,"choose",return_value=([item],dict(day=self.today.isoformat()))):
                bid=daily.scheduled(self.store,self.actor,cfg,self.today,1,"00:00")['id']
            with self.store.db(True) as db:
                row=db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r join batches b
                            on b.id=r.bid join templates t on t.id=r.template where r.bid=?""",(bid,)).fetchone()
                target=db.execute("select id from targets where batch=?",(bid,)).fetchone()[0]
                db.execute("update targets set done=1 where id=?",(target,))
                db.execute("insert into outputs(id,target,output,intake) values(?,?,?,'sent')",
                            (bid,target,runtime.packed(dict(status="ready",script="s"))))
                snap=dict(drama=dict(product=cfg['catalog'],content_id="345",language="en",product_id=product),
                          request=dict(app_id=product,content_id="345"))
                db.execute("""insert into ai_youtube_final_material(task_id,owner,version,sha256,snapshot,state,
                         material_id,receipt_id,created) values(?,'o',1,'sha',?,'ready',?,?,0)""",
                         (bid,runtime.packed(snap),str(product),bid))
            with mock.patch.object(pub,'submit',side_effect=[TimeoutError(),dict(run_id='fb')]) as send:
                recut.handoff(self.store,row)
                recut.handoff(self.store,row)
                self.assertEqual([c.args[2] for c in send.call_args_list],['x','fb'])
                self.assertTrue(all(c.args[5].startswith(prefix) and c.args[6]==[[str(product),'345']] for c in send.call_args_list))
            with self.store.db() as db:
                self.assertEqual([v['state'] for v in recut.deliveries(db,bid)],['核对中','已提交'])
