import unittest,json,tempfile,threading
import time
from pathlib import Path
from unittest.mock import patch
import requests

import engine,web
from engine import Comment,Fault,Monitor,timestamp
from rules import *
from facebook import fbcomment,Facebook
import youtube,xnet,tiktok

class OAuthIsolation(unittest.TestCase):
    def test_tiktok_watch_never_modifies_account_login(self):
        import install
        with patch.object(install,'run') as run, patch.object(install,'current_env') as read_env:
            install.switch('tt')
            run.assert_not_called()
            read_env.assert_not_called()
            install.dry('tt')
            self.assertNotIn('tt-scope.env',' '.join(run.call_args.args))
        self.assertNotIn('tt-scope.env',install.service('tt'))
        self.assertIn('x-scope.env',install.service('x'))

class TestFacebookCycle(unittest.TestCase):
    def test_pacing_and_due(self):
        from run import FacebookPace,next_due,OPTIONS
        pace=FacebookPace(48,0)
        self.assertEqual(pace.budget(0,18),0)
        for n in range(25,160,25):pace.budget(n,0)
        self.assertEqual(pace.cap,48)
        pace.throttle(160)
        pace.throttle(162)
        self.assertEqual(pace.cap,24)
        self.assertEqual(pace.budget(162,25),0)
        pace.budget(253,0)
        self.assertEqual(pace.cap,32)
        self.assertEqual(next_due("fb",OPTIONS["fb"][3],11,25,""),881)
        self.assertEqual(next_due("fb",900,11,25,"readonly_source"),85)
        self.assertEqual(next_due("youtube",2700,11,25,""),2725)

    def test_prefetch_groups_not_fragmented_by_worker_slots(self):
        from run import PageBatches
        from unittest.mock import Mock
        from concurrent.futures import Future
        pool=Mock()
        prepared=Future()
        pool.submit.return_value=prepared
        group=PageBatches()
        pages={str(i):None for i in range(1000,1065)}
        due={x:100 for x in pages}
        self.assertEqual(group.take(pool,pages,due,{},85,1),{})
        self.assertEqual(len(pool.submit.call_args.args[1]),64)
        self.assertEqual(group.take(pool,pages,due,{},89,5),{})
        prepared.set_result({})
        self.assertEqual(group.take(pool,pages,due,{},93,6),{})
        self.assertEqual(pool.submit.call_count,1)
        pages.pop("1000")
        picked=group.take(pool,pages,due,{},100,1)
        self.assertEqual(list(picked),["1001"])
        second=group.take(pool,pages,due,picked,101,64)
        self.assertEqual(len(second),63)
        self.assertFalse(set(second) & set(picked))
        self.assertEqual(pool.submit.call_count,2)

    def test_only_transient_reads_retried(self):
        from unittest.mock import Mock
        w=object.__new__(Facebook)
        with patch.dict(engine.env,{"FB_GRAPH_API_VERSION":"v24.0"}),patch("facebook.time.sleep"):
            w.request=Mock(side_effect=[Fault("http_500:1"),{"id":"1000"}])
            self.assertEqual(w.api("me",fields="id"),{"id":"1000"})
            self.assertEqual(w.request.call_count,2)
            for error in [Fault("ReadTimeout",True),Fault("ConnectionError"),Fault("http_500:1")]:
                w.request=Mock(side_effect=error)
                with self.assertRaises(Fault):w.api("1234","POST",is_hidden="true")
                w.request.assert_called_once()
            w.request=Mock(side_effect=Fault("http_400:10"))
            with self.assertRaises(Fault):w.api("1234_5678/comments")
            w.request.assert_called_once()

    def test_separate_page_credentials(self):
        import facebook
        settings=dict(FB_AUTO_MYSQL_HOST="101.32.56.53",FB_AUTO_MYSQL_PORT="63350",
                      FB_AUTO_MYSQL_USER="unit", FB_AUTO_MYSQL_PASSWORD="test")
        with patch.dict(engine.env,settings),patch.object(facebook.subprocess,"run") as read:
            with self.assertRaises(Fault):facebook.credentials_many(["1234","5678'"])
            read.assert_not_called()
            read.return_value.returncode=0
            read.return_value.stdout=b"1\n1234\t7\t6162\n5678\t7\t6263\n"
            groups=facebook.credentials_many(["1234","5678","7890"])
            self.assertEqual([list(x.values()) for x in groups.values()],[["ab"],["bc"],[]])
            self.assertIn("status<>1",read.call_args.args[0][-1])
            read.return_value.stdout=b"0\n1234\t7\t6162\n"
            with patch.object(facebook.time,'sleep'), self.assertRaises(Fault):facebook.credentials("1234")

    def test_permission_does_not_throttle_or_skip_fallback(self):
        from unittest.mock import Mock
        from concurrent.futures import Future
        w=object.__new__(Facebook)
        w.account="1234"
        w.pos={};w.start=10;w.client=requests.Session()
        w.info=Future()
        w.info.set_result({"1234":{"a":"t1","b":"t2"}})
        r=Mock(status_code=400)
        r.json.return_value={"error":{"code":10,"message":"requires pages_read_user_content"}}
        w.observe(r)
        self.assertTrue(w.missing_content)
        self.assertFalse(w.limited)
        w.api=Mock(return_value={"id":"1234"})
        w.posts=Mock(side_effect=[Fault('http_400:10'),{"data":[]}])
        w.login()
        self.assertEqual(w.pos["operator"],"b")
        w.observe(Mock(status_code=429))
        self.assertTrue(w.limited)
        w.client.close()

class TestRules(unittest.TestCase):
    def test_domain(self):
        allow=allowlist(" 例子.中国, Foo.COM.\nfoo.com")
        self.assertTrue(allowed("a.foo.com",allow))
        self.assertFalse(allowed("xfoo.com",allow))
        self.assertTrue(allowed(canonical("例子.中国"),allow))
        self.assertFalse(allowed("foo.com.bad.net",allow))
        for name in ["*","https://abc.com","test.com/?","test","user@fake.com","com","-fake.com","*.com"]:
            with self.assertRaises(ValueError):allowlist(name)
    def test_links(self):
        for msg,expected in [
            ("https://GY.g2flow.com/m/1 a.shop.co.id/x",{"gy.g2flow.com","a.shop.co.id"}),
            ("点击 https://youtu.be/test 或 youtube.com/watch?v=ax",{"youtu.be","youtube.com"}),
            ("https://gy.g2flow.com@bad.org",{"bad.org"}),
            ("https://l.facebook.com/l.php?u=https%3A%2F%2Fgy.g2flow.com%2Fabc",{"gy.g2flow.com"}),
            ("https://gy.g2flow.com，请看",{"gy.g2flow.com"}),
            ("https://gy.g2flow.com,https://bad.org",{"gy.g2flow.com","bad.org"}),
            ("https://gy.g2flow.com,spam.com",{"gy.g2flow.com","spam.com"}),
            ("https://gy.g2flow.com/s/1;youtu.be/123",{"gy.g2flow.com","youtu.be"}),
            ("https://gy.g2flow.com|https://spam.com",{"gy.g2flow.com","spam.com"}),
            ("https://gy.g2flow.com❤️",{"gy.g2flow.com"}),
            ("https://gy.g2flow.com,other@evil.net",{"evil.net"}),
            ("https://gy.g2flow.com/file?dest=example.org",{"gy.g2flow.com"}),
            ("⚠️ https://Exa\u200bmple.ORG/abc",{"example.org"}),
            ("Hello 世界 2026.12.21 user@test.com @me",set()),
            ("https://1.1.1.1/abc",{"1.1.1.1"}),
            ("https://例子.中国/",{canonical("例子.中国")}),
        ]:self.assertEqual(domains(msg),expected,msg)

    def test_channels(self):
        now="2026-12-21T10:11:00+0000"
        t=timestamp(now)
        self.assertEqual(timestamp(now.replace("+0000","Z")),t)
        c=fbcomment(dict(id="7",created_time=now,message="",is_hidden=False,
            attachment=dict(type="share",url="https://l.facebook.com/l.php?u=https%3A%2F%2Fspam.org")), "8")
        self.assertEqual(c.blocked(INITIAL),["spam.org"])
        x=xnet.parse(dict(id="7",created_at=now,conversation_id="6",text="https://t.co/k https://t.co/u",
            entities=dict(urls=[dict(url="https://t.co/k",expanded_url="https://gy.g2flow.com/s/1"),
                dict(url="https://t.co/u",expanded_url="https://x.com/me/status/7/photo/1")])))
        self.assertFalse(x.blocked(INITIAL))
        self.assertTrue(tiktok.parse(dict(comment_id="9",create_time=str(t),text="bad.xyz",status="HIDDEN"),"3").hidden)
        self.assertEqual(youtube.ytcomment({"id":"1","snippet":{"textDisplay":"youtu.be/abc","publishedAt":now,"parentId":"6"}},"5").parent,"6")

    def test_prose_and_real_urls(self):
        for s in ("PARTE 2.3.4.5 67","3.người này măt sẽ được sáng ra","3.172.14.36&",
                  "2.ci bölüm gelsin","Interesting.Next episode please","US.Army good 👍","it is a drama.lol",
                  "Next.art","Nice.next","Plz.movie name","s čaurom.Pa valjda","pelukan pompun.tk kera",
                  "EL.FINAL DE LA HISTORIA","ini pasti akan nyesel.film Dobol",
                  "Warum.jetzt wieder eine andere Sprache?", "tak boleh.ni orang panggil",
                  "señorona.me encanta la serie", "any.one knows where?", "voici la photo.il est petit"):
            self.assertEqual(domains(s),set(),s)
        for s in ("https://warum.jetzt", "https://2.3.4.5/", "2.3.4.5:890/abc", "hola t.me/a",
                  "en español.me/link", "safidrama.id", "https://youtu.be/xx", "here is foo.co", "see this youtu.be/ok", "site hey.me now",
                  "https://next.art", "nice.next/site", "https://plz.movie","official https://nyesel.film",
                  "some.site here", "nyesel.film", "el.final/1"):
            self.assertTrue(domains(s),s)

    def test_youtube_owner_root_not_viewers(self):
        t=dict(id='root',snippet=dict(authorChannelId=dict(value='me'),publishedAt=100,textDisplay="bad.org"))
        self.assertTrue(youtube.ytcomment(t,'vid','me').hidden)
        self.assertFalse(youtube.ytcomment(t,'vid','other').hidden)
        self.assertTrue(youtube.ytcomment(t,'vid','other',{'root'}).hidden)
        t["snippet"]["parentId"]="old"
        self.assertFalse(youtube.ytcomment(t,'vid','other').hidden)

    def test_public_owner_readback(self):
        from receipts import visible_from_other_channel
        t=dict(id='comment',snippet=dict(authorChannelId={'value':'chan'},videoId='vid'))
        r=dict(cid='comment',post='vid',account='chan',parent='')
        self.assertTrue(visible_from_other_channel(t,r))
        self.assertFalse(visible_from_other_channel(t,dict(r,account='viewer')))
        self.assertFalse(visible_from_other_channel(t,dict(r,post='other')))

class Fake(Monitor):
    def lookup(self,c):return c
    def login(self):pass
    def hide(self,c):
        self.sent.append(c.id)
        if c.id=="unknown":raise Fault("timeout",True)
        if c.id=="refused":raise Fault("403")
        return "verified"

class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        (root/"fb").mkdir()
        self.up=patch.multiple(engine,BASE=root,POLICY=root/"policy.json");self.up.start()
        self.w=patch.multiple(web,BASE=root,POLICY=root/"policy.json");self.w.start()
        self.now=int(time.time())-100
        engine.atomic(engine.POLICY,dict(start=self.now,version=1,domains=["safe.com"]))
        engine.setup("fb").close()
        self.m=Fake("fb","a",engine.policy());self.m.sent=[]
    def tearDown(self):
        self.doCleanups()
        self.m.db.close();self.m.client.close()
        self.up.stop();self.w.stop();self.tmp.cleanup()
    def test_only_new_including_replies(self):
        for cid,age,msg in [("old",-1,"bad.com"),("mixed",0,"safe.com and bad.com"),("safe",1,"aa.safe.com"),("nope",1,"thanks"),("reply",1,"youtu.be/123"),("mixed",0,"bad.com")]:
            self.m.visit(Comment(cid,self.now+age,msg,"old_video","old_parent"))
        self.assertEqual(self.m.sent,["mixed","reply"])
    def test_unknown_not_replayed(self):
        for _ in range(2):
            for id in ["unknown","refused","next"]:
                self.m.visit(Comment(id,self.now,"bad.com","7"))
        self.m.db.execute("update events set check_at=0 where cid='unknown'")
        self.m.reconcile()
        self.assertEqual(self.m.sent,["unknown","refused","next"])
        self.assertEqual(dict(self.m.db.execute("select cid,state from events")),dict(unknown="pending",refused="failed",next="verified"))
    def test_edit_and_settings(self):
        self.m.lookup=lambda c:Comment(c.id,c.when,"safe.com","7")
        self.m.visit(Comment("edited",self.now,"bad.tv","7"))
        self.assertFalse(self.m.sent)
        self.assertEqual(web.update("bad.tv",1,{"user_id":"1"})[0],200)
        self.assertEqual(web.update("extra.tv",1,{"user_id":"1"})[0],409)
        self.assertEqual(engine.policy()["start"],self.now)
        self.m.lookup=lambda c:c
        self.m.visit(Comment("new",self.now,"bad.tv","7"))
        self.assertFalse(self.m.sent)
    def test_youtube_reply_on_an_old_thread(self):
        y=youtube.YouTube("fb","chan",engine.policy())
        y.valid_posts={"old"};y.live_videos=lambda:{"old":"1"}
        y.pos={"ai_checked":0}
        y.lookup=lambda c:c
        y.hide=lambda c:self.m.hide(c)
        def item(key,when):
            return dict(id=key,snippet=dict(publishedAt=when,textDisplay="https://youtu.be/abc"))
        top=item("top",self.now-800)
        answer=item("new",self.now+1)
        answer["snippet"]["parentId"]="top"
        y.threads=lambda *args:{"items":[dict(snippet=dict(channelId="chan",videoId="old",topLevelComment=top,totalReplyCount=1))]}
        y.api=lambda *a,**kw:{"items":[answer]}
        y.scan()
        self.assertEqual(self.m.sent,["new"])
        y.db.close();y.client.close()

    def test_facebook_use_hide_capable_credential(self):
        m=Facebook("fb","123",engine.policy())
        m.pos["operator"]="first"
        m.creds=dict(first="readonly",second="moderator")
        seen=[]
        def api(path,method="GET",**p):
            if path=="me":return {"id":"123"}
            if method=="POST":
                seen.append((path,p["is_hidden"]))
                return {"success":True}
            return {"id":"1","message":"https://bad.cc","created_time":self.now,
                "can_hide":m.client.headers.get("Authorization")=="Bearer moderator","is_hidden":bool(seen)}
        m.api=api
        for _ in range(2):m.visit(Comment("1",self.now,"https://bad.cc","5"))
        self.assertEqual(seen,[("1","true")])
        self.assertEqual(m.db.execute("select state from events").fetchone()[0],"verified")
        m.db.close();m.client.close()

    def test_youtube_held_not_rejected(self):
        y=youtube.YouTube("fb","chan",engine.policy())
        called=[]
        y.api=lambda *a,**kw:called.append((a,kw))
        y.hide(Comment("123",self.now,"youtu.be","video"))
        self.assertEqual(called,[(("comments/setModerationStatus","POST"),dict(id="123",moderationStatus="heldForReview"))])
        y.db.close();y.client.close()

    def test_live_sweep_only(self):
        import backfill
        q=patch.object(backfill,"BASE",engine.BASE)
        q.start();self.addCleanup(q.stop)
        w=backfill.Page("fb","123",engine.policy())
        db=backfill.init("fb")
        self.addCleanup(w.db.close);self.addCleanup(w.client.close);self.addCleanup(db.close)
        w.work=db;w.cutoff=self.now+20;w.links=0;w.confirmed=set()
        w.api=lambda path,**opts:{"id":path,"is_published":path=="123_9"}
        w.lookup=lambda c:c
        w.hide=lambda c:self.m.hide(c)
        old=self.now-9000
        for id,post,when,msg in [("1","123_9",old,"https://safe.com"),("2","123_8",old,"https://bad.cc"),
            ("3","123_9",old,"https://youtu.be/123"),("3","123_9",old,"https://youtu.be/123"),
            ("4","123_9",self.now+50,"https://bad.cc"),("5","123_9",old,"https://bad.cc")]:
            if id=="5":web.update("safe.com bad.cc",1,{"user_id":"1"})
            w.process_comment(Comment(id,when,msg,post))
        self.assertEqual(self.m.sent,["3"])
        self.assertEqual(engine.policy()['start'],self.now)
        self.assertFalse(w.reserve(Comment('3',old,'https://bad.cc','123_9'),['bad.cc']))
        self.assertEqual(w.db.execute("select state from events where cid='3'").fetchone()[0],'verified')
        self.assertEqual(db.execute("select reason from issues where object='2'").fetchone()[0],"post_not_live")

    def test_channel_sweep_public_and_owned(self):
        import backfill
        w=backfill.Channel("fb","channel",engine.policy())
        self.addCleanup(w.db.close);self.addCleanup(w.client.close)
        w.confirmed=set();w.post=lambda i:None
        w.api=lambda *a,**k:{"items":[{"id":v,"snippet":{"channelId":o},"status":{"uploadStatus":"processed","privacyStatus":vis}}
            for v,o,vis in [('a','channel','private'),('b','x','public'),('c','channel','public')]]}
        w.online(['a','b','c'])
        self.assertEqual(w.confirmed,{'c'})

    def test_cookie_role_and_save(self):
        srv=web.ThreadingHTTPServer(("127.0.0.1",0),web.Handler)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        try:
            url="http://127.0.0.1:"+str(srv.server_port)+"/api/comment-watch/"
            h={"Origin":"https://ai.yingliangads.com","X-Comment-Watch":"1"}
            data={"domains":"ok.org","version":1}
            self.assertEqual(requests.get(url+"status").status_code,401)
            with patch.object(web,'actor',return_value={"user_id":"1","role":"user","permissions":{"social_analytics":True}}):
                self.assertEqual(requests.get(url+"status").status_code,200)
                self.assertEqual(requests.post(url+"rules",headers=h,json=data).status_code,403)
            with patch.object(web,'actor',return_value={"user_id":"1","role":"admin"}):
                self.assertEqual(requests.post(url+"rules",json=data).status_code,403)
                self.assertEqual(requests.post(url+"rules",headers=h,json=data).json()["config"]["domains"],["ok.org"])
                self.assertEqual(requests.post(url+"check",headers=h,json=dict(data,text="ok.org bad.com")).json()["blocked"],["bad.com"])
        finally:srv.shutdown();srv.server_close()

if __name__=="__main__":unittest.main()
