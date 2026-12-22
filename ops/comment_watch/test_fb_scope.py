import unittest,sqlite3,tempfile
from pathlib import Path
from unittest.mock import Mock,patch
import requests
from facebook import Facebook,inventory
import engine,fb_scope

class ReceiptScope(unittest.TestCase):
    def test_only_published_and_not_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"publishing.db"
            db=sqlite3.connect(f)
            db.executescript("""
                create table fb_auto_task(page_id,graph_post_id,status);
                create table fb_video_task(page_id,graph_post_id,status);
                create table fb_video_page(page_id,deleted);
                insert into fb_video_page values('1111',0),('4444',1),('5555',0);
                insert into fb_auto_task values ('1111','2222','published'),('1111','3333','unknown'),
                ('1111','','published'),('4444','3333','published'),('1111','4444_1234','published');
                insert into fb_video_task values('1111','2222','published'),('6666','6666_1020','published');
            """)
            db.close()
            with patch.dict(engine.env,FB_AUTO_POST_DB_PATH=str(f)):
                self.assertEqual(inventory()[0],{'1111':('2222',),'6666':('6666_1020',)})

    def test_id_resolution_and_visibility_before_visiting(self):
        m=object.__new__(Facebook)
        m.account="1111";m.video_ids=("2222","3333","4444","5555","6666","1111_8000")
        m.mapped={};m.valid_posts=set();m.fields="comments";m.pos={};m.err=""
        def video(vid,page="1111",live=True):
            return {"id":vid,"post_id":"9"+vid,"published":live,"from":{"id":page}}
        def post(pid,live=True):
            return {"id":pid,"is_published":live,"comments":{"data":[]}}
        m.many=Mock(side_effect=[
           {"2222":video("2222"),"3333":video("3333","1234"),"4444":video("4444",live=False),
            "5555":video("5556"),"7777":video("7777")},
           {"1111_92222":post("1111_92222"),"1111_8000":post("1111_8000",False),
            "1111_99999":post("1111_99999"),"8888_92222":post("8888_92222")}])
        m.batch=m.posts(0)
        m.comments=Mock()
        m.scan()
        self.assertEqual(m.many.call_args_list[1].args[0],("1111_92222","1111_8000"))
        self.assertEqual(m.valid_posts,{"1111_92222"})
        m.comments.assert_called_once_with("1111_92222",{"data":[]})

    def test_no_unrelated_comment_recheck(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(engine,'BASE',Path(tmp)):
            (Path(tmp)/'fb').mkdir();engine.setup('fb').close()
            m=Facebook('fb','1111',dict(start=1,version=1,domains=[]))
            try:
                m.save(engine.Comment("cid",100,"bad.org","1111_7777"),"pending")
                m.valid_posts={"1111_3333"};m.lookup=Mock()
                m.reconcile()
                m.lookup.assert_not_called()
                self.assertEqual(m.db.execute('select state from events').fetchone()[0],'pending')
            finally:m.db.close();m.client.close()

    def test_permission_cannot_be_inferred_from_video_metadata(self):
        m=object.__new__(Facebook);m.account="1111";m.video_ids=("2222",)
        m.fields="comments";m.mapped={}
        m.many=Mock(side_effect=[{'2222':{'id':'2222','from':{'id':'1111'},'post_id':'7777','published':True}},
                                 engine.Fault('http_400:10')])
        with self.assertRaises(engine.Fault):m.posts(0)
