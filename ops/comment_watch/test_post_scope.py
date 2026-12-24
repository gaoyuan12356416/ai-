"""Receipt-only discovery, persistent cursors and old-thread reply regression tests."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import engine, youtube, xnet, tiktok
from engine import Comment, Fault
from post_scope import Target


class Scope(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.path=root/"publisher.sqlite3"
        self.db=sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        for ctx in (patch.object(engine,"BASE",root),
                    patch.dict(engine.env,DRAMA_JOB_DB_PATH=str(self.path),
                               TT_ACCOUNTS_CLIENT_ID="app",X_ACCOUNTS_DB=str(self.path))):
            ctx.start()
            self.addCleanup(ctx.stop)
        for lane in ["youtube","x","tt"]:
            (root/lane).mkdir()
            engine.setup(lane).close()

    def worker(self,cls,lane,posts,stale=None):
        w=cls(lane,"account",dict(start=100,version=1,domains=[]))
        self.addCleanup(w.client.close)
        self.addCleanup(w.db.close)
        w.now=1000
        w.pos=stale or {}
        w.info=Target("identity",tuple(posts))
        w.authorize=Mock()
        w.login()
        return w

    def test_youtube_receipts_exclude_schedules_unknown_removed_and_foreign(self):
        self.db.executescript("""
          create table drama_youtube_publish(id integer primary key, app_id,channel_id,video_id,status);
          create table youtube_channel_removal(channel_id,removed);
          insert into youtube_channel_removal values('gone',1);
          insert into drama_youtube_publish values
          (1,1,'chan','aaaaaaaaaaa','published'),(2,1,'gone','bbbbbbbbbbb','published'),
          (3,1,'chan','ccccccccccc','scheduled'),(4,1,'chan','ddddddddddd','unknown'),
          (5,1,'chan','eeeeeeeeeee','failed'),(6,1,'chan','aaaaaaaaaaa','published'),
          (7,1,'chan','bad-id','published'),(8,1,'chan','','published');
        """)
        rows=[('1','2',x,'3') for x in ['chan','gone','foreign']]+[('9','8','chan','4')]
        with patch.object(youtube,"services",return_value=(lambda q:rows,None,None)):
            self.assertEqual(youtube.inventory(),({'chan':Target(('1','2','3'),('aaaaaaaaaaa',))},0))

    def test_youtube_no_channel_feed_new_reply_on_preexisting_root(self):
        w=self.worker(youtube.YouTube,"youtube",["old","deleted","moved"],
                      {"cursor":"foreign","replies":[["foreign","external",None]]})
        requests=[]
        def video(v,channel="account"):
            return dict(id=v,snippet=dict(channelId=channel),status=dict(uploadStatus="processed",
                        privacyStatus="public"),statistics=dict(commentCount="1"))
        def item(cid,t,parent=""):
            return dict(id=cid,snippet=dict(publishedAt=t,channelId="account",parentId=parent,textOriginal="spam.com"))
        def thread(vid,root):
            return dict(snippet=dict(channelId="account",videoId=vid,topLevelComment=root,totalReplyCount=1))
        def api(path,**kw):
            requests.append((path,kw))
            if path=="videos":return {"items":[video("old"),video("outside"),video("moved","other")]}
            if path=="commentThreads":
                self.assertEqual(kw["videoId"],"old")
                self.assertNotIn("allThreadsRelatedToChannelId",kw)
                if kw["pageToken"]:return {"items":[thread("old",item("oldroot",1))]}
                return {"items":[thread("outside",item("evil",150))],"nextPageToken":"more"}
            self.assertEqual((path,kw["parentId"]),("comments","oldroot"))
            return {"items":[item("reply",120,"oldroot"),item("wrong",120,"foreign")]}
        w.api=api
        w.lookup=lambda c:c
        w.apply=Mock()
        w.scan();w.scan()
        self.assertEqual([(a.args[0].id,a.args[0].post) for a in w.apply.call_args_list],[("reply","old")])
        self.assertEqual(w.valid_posts,{"old"})
        self.assertNotIn("foreign",str(requests))

    def test_youtube_empty_section_rotates_and_disabled_is_local(self):
        ids=[str(i) for i in range(16)]
        w=self.worker(youtube.YouTube,"youtube",ids+["broken","active"])
        w.live_videos=lambda:dict({v:"0" for v in ids},broken="8",active="1")
        touched=[]
        def threads(vid,*args):
            if vid=="broken":raise Fault("http_403:commentsDisabled")
            touched.append(vid)
            return {"items":[]}
        w.threads=threads
        for _ in range(8):w.scan()
        self.assertEqual(set(touched),set(ids+["active"]))
        self.assertEqual(touched.count("active"),8)
        self.assertEqual(w.pos["disabled"],1)

    def test_x_owner_direct_and_relay_only(self):
        self.db.executescript("""
          create table x_authorized_account(id,x_user_id,scopes_json,deleted_at,status,publish_approved);
          insert into x_authorized_account values
             (1,'u','["tweet.moderate.write"]','','active',1),
             (2,'relay','["tweet.moderate.write"]','','active',1),
             (3,'waiting','[]','','active',1),(4,'noPosts','[]','','active',1);
          create table x_post_queue(id,account_id,delivery_mode,relay_account_id);
          create table x_post_publish_log(id,queue_id,account_id,x_post_id,status,unknown_outcome);
          create table x_post_repost_ledger(queue_id,status,target_account_id,relay_account_id,source_post_id,source_published_at);
          insert into x_post_queue values(1,1,'direct',null),(2,1,'premium_relay_repost',2),
             (3,1,'premium_relay_repost',2),(4,1,'direct',null),(5,3,'direct',null),(6,1,'direct',null);
          insert into x_post_publish_log values(1,1,1,'101','published',0),(2,2,1,'102','published',0),
             (3,3,1,'103','published',0),(4,4,1,'104','failed',0),(5,5,3,'105','published',0),
             (6,6,1,'106','published',1);
          insert into x_post_repost_ledger values(2,'reposted',1,2,'102','yesterday'),(3,'reposted',1,2,'999','yesterday');
        """)
        self.assertEqual(xnet.inventory(),({'1':Target('u',('101',)),'2':Target('relay',('102',))},1))

    @patch.object(xnet,"pace_search")
    def test_x_only_conversations_reply_window_paging_and_scope_shrink(self,pace):
        ids=[str(1000000000000000000+i) for i in range(13)]
        w=self.worker(xnet.X,"x",ids,{"next":"oldmention","query_next":"oldtoken","since":900})
        w.apply=Mock()
        w.lookup=lambda c:c
        calls=[]
        def tweet(key,conversation):
            return dict(id=key,text="spam.com",created_at=160,conversation_id=conversation,
                        referenced_tweets=[{'type':'replied_to','id':'nested'}])
        def request(url,params):
            self.assertEqual(url,xnet.API+"tweets/search/recent")
            self.assertLessEqual(len(params['query']),512)
            calls.append(params)
            if len(calls)==1:return {'data':[tweet('external','9')],'meta':{'next_token':'continuation'}}
            if params.get("next_token"):return {'data':[tweet('reply',ids[0])]}
            return {'data':[]}
        w.request=request
        w.scan();w.now+=600;w.scan()
        self.assertEqual(calls[2]["next_token"],"continuation")
        self.assertEqual(calls[2]["start_time"],calls[0]["start_time"])
        self.assertEqual(calls[2]["end_time"],calls[0]["end_time"])
        self.assertNotIn('has:links',calls[0]['query'])
        self.assertEqual([a.args[0].id for a in w.apply.call_args_list],['reply'])
        w.pos['pages']['removed']=[100,200,'unsafe']
        w.scan()
        self.assertEqual(w.pos['pages'],{})

    def test_tiktok_match_tenant_success_only(self):
        self.db.executescript("""
          create table accounts(id,open_id,tenant_key,scopes,client_id,disconnected,token);
          insert into accounts values('a','u','tenant','["comment.list","comment.list.manage","video.list"]','app',0,'ok');
          create table channel_publish_receipts(account_id,publish_id,tenant,state,result,updated);
        """)
        for i,(tenant,status,ids) in enumerate([("tenant","published",["123","123"]),
                 ("other","published",["900"]),("tenant","reconciling",["901"]),
                 ("tenant","published",[])]):
            self.db.execute("insert into channel_publish_receipts values(?,?,?,?,?,?)",
                ("a",str(i),tenant,status,json.dumps(dict(status="PUBLISH_COMPLETE",post_ids=ids)),i))
        self.db.commit()
        with patch.object(tiktok,"db",side_effect=lambda:engine.source(self.path)):
            self.assertEqual(tiktok.inventory(),({"a":Target("u",("123",),("3",))},0))

    def test_tiktok_late_post_id_only_from_original_receipt(self):
        w=self.worker(tiktok.TikTok,"tt",[])
        w.unresolved=("first","second")
        w.api=Mock(side_effect=[dict(status="PUBLISH_COMPLETE",post_ids=["123"]),
                                dict(status="PROCESSING",post_ids=["999"])])
        w.resolve_pending();w.resolve_pending()
        self.assertEqual(w.valid_posts,{"123"})
        self.assertEqual([(c.args[0],c.kwargs['publish_id']) for c in w.api.call_args_list],
                         [("publish/status","first"),("publish/status","second")])
        w.unresolved=()
        w.valid_posts.clear()
        w.resolve_pending()
        self.assertFalse(w.valid_posts)
        self.assertEqual(w.pos["resolved"],{})

    def test_tiktok_scope_prunes_reply_tasks_keeps_new_nested_replies(self):
        w=self.worker(tiktok.TikTok,"tt",["123"],dict(scope='ai',videos=['removed'],
                 replies=[['forbidden','removed',None]],comments={'removed':'never'}))
        w.lookup=lambda c:c
        w.apply=Mock()
        def item(cid,vid,when):
            return dict(comment_id=cid,video_id=vid,create_time=when,text='spam.com',status='PUBLIC')
        def api(path,**kw):
            self.assertEqual(kw["video_id"],"123")
            if path=="comment/list":
                return {"comments":[dict(item('root','123',1),replies=1),item('bad','555',150)]}
            self.assertEqual((path,kw['comment_id']),('comment/reply/list','root'))
            return {'replies':[item('new','123',150),item('else','555',160)]}
        w.api=api
        w.scan()
        self.assertEqual([(a.args[0].id,a.args[0].parent) for a in w.apply.call_args_list],[('new','root')])
        self.assertNotIn("removed",str(w.pos))

    def test_stale_failures_do_not_replay_or_starve_valid_readback(self):
        for cls,lane in [(youtube.YouTube,'youtube'),(xnet.X,'x'),(tiktok.TikTok,'tt')]:
            w=self.worker(cls,lane,["ok"])
            for i in range(23):w.save(Comment(str(i),120,"spam.com","removed"),"failed")
            w.save(Comment("good",130,"spam.com","ok"),"pending")
            w.db.execute("update events set check_at=0")
            w.lookup=Mock()
            w.confirm=Mock(return_value=True)
            w.hide=Mock()
            bad=Comment("other",120,"spam.com","removed")
            w.visit(bad);w.apply(bad);w.reconcile()
            w.lookup.assert_not_called()
            w.hide.assert_not_called()
            w.confirm.assert_called_once()
            self.assertEqual(w.db.execute("select state from events where cid='good'").fetchone()[0],"verified")
            self.assertEqual(w.db.execute("select count(*) from events where state='failed'").fetchone()[0],23)
