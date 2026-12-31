"""End-to-end isolated schedule, intake review and two independent delivery ledgers."""
import json
from datetime import datetime
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'features'))
from ai_video_editing import runtime
from clip_batches import recut, recut_publish as pub, romance_daily as daily, romance_review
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
        for invalid in [dict(plan(),recut={}),dict(plan(2373),free_only=False),dict(plan(),max_materials=5),
                        dict(plan(),intake="review"),dict(plan(),recut=dict(plan()['recut'],targets=[]))]:
            with self.assertRaises(runtime.Fault):
                normalize(invalid)
        cfg = self.store.save(self.actor,plan())
        with self.assertRaises(runtime.Fault):
            self.store.preview(self.actor,dict(template_id=cfg["id"],version=1))
        with mock.patch.object(pub,'templates',return_value=[dict(id='55',capacity=2)]):
            with self.assertRaises(runtime.Fault):
                self.store.save(self.actor,plan())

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
                self.assertEqual((len(cur),len({v["rid"] for v in cur}),daily.remaining(cur)),(4,4,0))
                self.assertFalse(daily.slot(db,cfg,self.today))
            recut.history(self.store,runtime.owner(self.actor),dict(languages=[],recut=dict(
                resource_days=5,parent_days=5)),self.today)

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
