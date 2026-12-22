import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
import requests
import engine,review,web,facebook,youtube,tiktok,xnet
from engine import Comment,Fault
from backfill_text import recover

class Sandbox(engine.Monitor):
    writes=[]
    visible=False
    fault=None
    def login(self):pass
    def lookup(self,c):return c
    def hide(self,c):return "verified"
    def inspect_comment(self,c,writing=False):
        return Comment(c.id,c.when,self.body,c.post,c.parent,not Sandbox.visible)
    def unhide(self,c):
        self.writes.append(c.id)
        if self.fault:raise self.fault
        Sandbox.visible=True

class Review(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        (root/"fb").mkdir()
        for lib in (engine,web):
            p=patch.multiple(lib,BASE=root,POLICY=root/"policy.json");p.start();self.addCleanup(p.stop)
        engine.atomic(engine.POLICY,dict(start=100,version=2,domains=["safe.org"]))
        self.db=engine.setup("fb");self.addCleanup(self.db.close)
        self.m=Sandbox("fb","page",engine.policy())
        self.addCleanup(self.m.db.close);self.addCleanup(self.m.client.close)
        Sandbox.writes=[];Sandbox.visible=False;Sandbox.fault=None
        Sandbox.body="hi\nhttps://bad.com/arabic/مرحبا <a> 👋"
        self.c=Comment("cid",120,Sandbox.body,"post","parent")
        self.m.visit(self.c)
        self.obj=dict(lane="fb",account="page",cid="cid",ticket=self.row()["ticket"])
        self.actor={"user_id":"admin","role":"admin"}
        engine.atomic(root/"fb"/"summary.json",{"rows":[],"problems":[]})

    def row(self):
        return review.admin_rows("fb")[0]

    def request(self):
        self.assertEqual(review.enqueue(self.obj,self.actor)[0],202)

    def tick(self):
        review.process_one("fb",Sandbox,{"page":None})

    def test_roundtrip_and_edited(self):
        self.assertEqual(self.row()['body'],Sandbox.body)
        self.request();self.request()
        self.assertNotIn('ticket',self.row())
        self.assertEqual(self.row()['state'],'restoring')
        self.tick();self.tick()
        self.assertEqual(self.row()['state'],'restored')
        self.assertEqual(self.db.execute("select actor from restore_log").fetchone()[0],'admin')
        self.assertEqual(Sandbox.writes,['cid'])
        self.assertEqual(review.enqueue(self.obj,self.actor)[0],409)
        self.m.visit(self.c)
        self.assertEqual(self.row()['state'],'restored')
        self.m.visit(Comment("cid",120,"https://bad.com/different","post","parent"))
        self.assertEqual(self.row()['state'],'verified')
        self.assertEqual(self.row()['body'],"https://bad.com/different")
        self.assertEqual(review.enqueue(self.obj,self.actor)[0],409)

    def test_matching_snapshot_required(self):
        for change in (dict(cid="other"),dict(account="other"),dict(ticket="stale")):
            self.assertEqual(review.enqueue(dict(self.obj,**change),self.actor)[0],409)
        self.request()
        Sandbox.body="https://changed.org"
        self.tick()
        self.assertFalse(Sandbox.writes)
        self.assertEqual(self.row()["reason"],"restore_changed")
        self.assertNotEqual(self.obj['ticket'],self.row()['ticket'])

    def test_snapshot_and_pending_atomic(self):
        c=Comment("other",122,"https://example.org/","post")
        with patch.object(self.m,"capture",side_effect=RuntimeError("storage")):
            with self.assertRaises(RuntimeError):self.m.apply(c)
        self.assertEqual(self.db.execute("select count(*) from events").fetchone()[0],1)

    def test_unknown_recheck_only(self):
        Sandbox.fault=Fault("timeout",True)
        self.request();self.tick()
        self.assertEqual(self.row()['state'],'restoring')
        self.assertEqual(self.row()['reason'],'restore_check')
        self.assertEqual(review.enqueue(self.obj,self.actor)[0],409)
        self.m.visit(self.c);self.m.reconcile()
        for visible in (False,True):
            Sandbox.visible=visible
            self.db.execute("update restore_log set recheck=0")
            self.tick()
            self.assertEqual(self.row()['state'],'restored' if visible else 'restoring')
            self.assertEqual(Sandbox.writes,['cid'])

    def test_restart_after_claim_and_after_submit(self):
        self.request()
        j=review.claim(self.db,"fb")
        self.assertEqual(self.row()['state'],'restoring')
        review.record(self.db,j,"submitted","check")
        self.db.execute("update restore_log set recheck=0")
        self.tick()
        self.assertEqual(self.row()['state'],'restoring')
        self.assertFalse(Sandbox.writes)

    def test_refused_only_retries_by_new_admin_action(self):
        self.request();Sandbox.fault=Fault("permission");self.tick();self.tick()
        self.assertEqual(self.row()["reason"],"restore_permission")
        self.assertEqual(Sandbox.writes,['cid'])
        self.assertEqual(review.enqueue(self.obj,self.actor)[0],409)
        Sandbox.fault=None;self.obj["ticket"]=self.row()["ticket"]
        self.request();self.tick()
        self.assertEqual(self.row()['state'],'restored')
        self.assertEqual(Sandbox.writes,['cid','cid'])

    def test_already_public(self):
        Sandbox.visible=True
        self.request();self.tick()
        self.assertEqual(self.row()['state'],'restored')
        self.assertFalse(Sandbox.writes)

    def test_readback_source_and_no_overwrite(self):
        self.db.execute("delete from comment_text")
        self.assertNotIn('ticket',self.row())
        r=review.recent(self.db)[0]
        self.assertEqual(recover(self.db,r,self.m),"verified")
        Sandbox.body="edited"
        self.assertEqual(recover(self.db,r,self.m),"unchanged")
        self.assertEqual(self.row()["body"],self.c.text)
        self.db.execute("delete from comment_text")
        self.assertEqual(recover(self.db,r,self.m),"readback")
        self.assertEqual(self.row()["body"],"edited")
        self.assertFalse(Sandbox.writes)

    def test_roles_csrf_and_server_owned_actor(self):
        srv=web.ThreadingHTTPServer(("127.0.0.1",0),web.Handler)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        self.addCleanup(srv.server_close);self.addCleanup(srv.shutdown)
        url="http://127.0.0.1:"+str(srv.server_port)+"/api/comment-watch/"
        headers={"Origin":"https://ai.yingliangads.com","X-Comment-Watch":"1"}
        def post(h):return requests.post(url+"restore",headers=h,json=dict(self.obj,actor="forged")).status_code
        self.assertEqual(post(headers),401)
        with patch.object(web,"actor",return_value={"role":"user","permissions":{"social_analytics":True}}):
            self.assertFalse(requests.get(url+"status").json()["lanes"]["fb"]["rows"])
            self.assertEqual(post(headers),403)
        with patch.object(web,"actor",return_value=self.actor):
            self.assertEqual(requests.get(url+"status").json()["lanes"]["fb"]["rows"][0]['body'],Sandbox.body)
            self.assertEqual(post({}),403)
            self.assertEqual(post(dict(headers,Origin="https://example.org")),403)
            self.assertEqual(post(headers),202)
        self.tick()
        self.assertEqual(self.db.execute("select actor from restore_log").fetchone()[0],"admin")

    def test_card_snapshot_and_text_only_row(self):
        from urllib.parse import quote
        url="https://example.org/story?a=%2F&key=1#part"
        card=dict(type="share",title="<img> 👋",url="https://l.facebook.com/l.php?u="+quote(url,safe="")+"&h=temporary")
        c=facebook.fbcomment(dict(id="attached",created_time=123,attachment=card),"post")
        self.m.visit(c)
        rows={r["cid"]:r for r in review.admin_rows("fb")}
        self.assertNotIn("card",rows["cid"])
        self.assertEqual(rows["attached"]["body"],"")
        self.assertEqual(rows["attached"]["card"],dict(title="<img> 👋",url=url,origin="original"))
        self.assertNotIn("temporary",json.dumps(rows))
        self.assertIn("ticket",rows["attached"])
        self.assertNotIn("card",json.dumps(web.read_status(False)))
        self.db.execute("update events set fingerprint='different' where cid='attached'")
        self.assertFalse(any("card" in r for r in review.admin_rows("fb")))

    def test_card_recovery_keeps_existing_receipt_and_ticket(self):
        c=facebook.fbcomment(dict(id="attached",created_time=123,message="hello",
            attachment=dict(type="share",title="tap",url="https://lm.facebook.com/l.php?u=https%3A%2F%2Fexample.org&h=1")),"post")
        self.m.visit(c)
        self.db.execute("delete from fb_cards")
        r=next(x for x in review.recent(self.db,True) if x["cid"]==c.id)
        before=review.ticket(r)
        c.extra=(c.extra[0]+"23",)
        with patch.object(self.m,"inspect_comment",return_value=c):
            c.text="later edit"
            self.assertEqual(recover(self.db,r,self.m),"unchanged")
            c.text="hello"
            self.assertEqual(recover(self.db,r,self.m),"card")
            self.assertEqual(recover(self.db,r,self.m),"unchanged")
        after=next(x for x in review.admin_rows("fb") if x["cid"]==c.id)
        self.assertEqual(after["ticket"],before)
        self.assertEqual(after["card"],dict(title="tap",url="https://example.org",origin="readback"))

class Platform(unittest.TestCase):
    def test_card_destinations(self):
        from urllib.parse import quote
        url="https://example.org/a%2Bb?x=a+b&y=42#hello"
        inner="https://l.facebook.com/l.php?u="+quote(url,safe="")+"&h=private"
        self.assertEqual(facebook.card_destination("https://lm.facebook.com/l.php?u="+quote(inner,safe="")),url)
        self.assertEqual(facebook.card_destination(url),url)
        self.assertEqual(facebook.share_card(dict(type="link",target=dict(url=inner))),("",url))
        self.assertEqual(facebook.share_card(dict(type="photo",url=url)),())
        for invalid in (None,"javascript:alert(1)","data:abc","https://l.facebook.com/l.php?h=secret","https://[bad","https://user:pass@example.org"):
            self.assertEqual(facebook.card_destination(invalid),"")

    def test_facebook_visibility_and_dynamic_link(self):
        m=object.__new__(facebook.Facebook)
        m.account='1234';m.client=requests.Session();self.addCleanup(m.client.close)
        m.creds={'a':'abc'};m.preferred='a'
        row=dict(id="456_7",created_time=100,message="original",is_hidden=True,can_hide=True)
        m.api=Mock(side_effect=[{"id":"1234"},row,{"success":True}])
        c=m.inspect_comment(Comment("456_7",100,"","1234_456"),True)
        self.assertTrue(c.hidden);m.unhide(c)
        m.api.assert_called_with("456_7","POST",is_hidden="false")
        def key(h):
            return facebook.fbcomment(dict(row,attachment=dict(type="share",
               url="https://l.facebook.com/l.php?u=https%3A%2F%2Fexample.org&h="+h)),c.post)
        self.assertNotEqual(key("1").key(),key("2").key())
        self.assertEqual(key("1").review_key(),key("2").review_key())
        m.api=Mock(side_effect=[{"id":"1234"},dict(row,is_hidden=None)])
        with self.assertRaises(Fault):m.inspect_comment(c)

    def test_youtube_held_reply_and_visible(self):
        m=object.__new__(youtube.YouTube)
        m.account="chan";m.first_ids=set()
        sp=dict(publishedAt=120,channelId="chan",videoId="post",textOriginal="hi",parentId="p",moderationStatus="heldForReview")
        item=dict(id="cid",snippet=sp)
        j=dict(items=[dict(snippet=dict(topLevelComment=dict(id="p")),replies=dict(comments=[item]))])
        m.api=Mock(side_effect=[{"items":[]},j,{},{"items":[dict(item,snippet=dict(sp,moderationStatus="published"))]}])
        c=Comment("cid",120,"","post","p")
        self.assertTrue(m.inspect_comment(c,True).hidden)
        m.unhide(c);m.api.assert_called_with("comments/setModerationStatus","POST",id="cid",moderationStatus="published")
        self.assertFalse(m.inspect_comment(c).hidden)
        sp.pop("parentId");m.first_ids.add("cid")
        m.api=Mock(return_value={"items":[item]})
        with self.assertRaises(Fault):m.inspect_comment(c,True)

    def test_x_original_and_tiktok_grant(self):
        c=xnet.parse(dict(id="7",created_at=120,conversation_id="3",text="https://t.co/x",
            entities=dict(urls=[dict(url="https://t.co/x",expanded_url="https://example.org")])))
        self.assertEqual(c.body,"https://t.co/x")
        m=object.__new__(xnet.X);m.set_hidden=Mock(return_value=True)
        self.assertTrue(m.unhide(c));m.set_hidden.assert_called_once_with(c,False)
        t=object.__new__(tiktok.TikTok);t.grant_blob="old"
        t.row=Mock(return_value={"token":"changed"});t.api=Mock()
        with self.assertRaises(Fault):t.unhide(c)
        t.api.assert_not_called()
        t.grant_blob="changed";t.unhide(c)
        t.api.assert_called_once_with("comment/hide","POST",video_id="3",comment_id="7",action="UNHIDE")

    def test_yt_public_omits_video_and_status(self):
        m=object.__new__(youtube.YouTube);m.account="chan";m.first_ids=set()
        c=Comment("reply",120,"","post","parent")
        comment=dict(items=[dict(id="reply",snippet=dict(parentId="parent",channelId="chan",textOriginal="hi",publishedAt=120))])
        thread=dict(items=[dict(snippet=dict(channelId="chan",videoId="post",topLevelComment=dict(id="parent")))])
        m.api=Mock(side_effect=[comment,thread]*3+[comment,dict(items=[])])
        m.public_readback=Mock(side_effect=[False,True])
        m.dry=True
        self.assertIsNone(m.inspect_comment(c).hidden)
        m.public_readback.assert_not_called()
        m.dry=False
        with self.assertRaisesRegex(Fault,"visibility_unknown"):m.inspect_comment(c)
        self.assertIs(m.inspect_comment(c).hidden,False)
        with self.assertRaisesRegex(Fault,"thread_mismatch"):m.inspect_comment(c)
