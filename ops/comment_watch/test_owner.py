import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import backfill
import engine
import reclassify_owner as migration
import review
from engine import Comment, policy
from facebook import Facebook, fbcomment


class PageOwner(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        (root/"fb").mkdir()
        paths=patch.multiple(engine,BASE=root,POLICY=root/"rules.json")
        paths.start()
        self.addCleanup(paths.stop)
        self.now=int(time.time())-5
        engine.atomic(engine.POLICY,dict(start=self.now,version=2,domains=["safe.com"]))
        engine.setup("fb").close()
        self.m=self.worker(Facebook)
        self.db=self.m.db

    def worker(self,cls):
        m=cls("fb","1234",policy())
        self.addCleanup(m.client.close)
        self.addCleanup(m.db.close)
        m.creds={"a":"one"}
        m.pos["operator"]="a"
        return m

    def data(self,cid="a",author="1234",parent="",can_hide=False,**kw):
        t=dict(id=cid,created_time=self.now,message="https://bad.org/x",is_hidden=False,can_hide=can_hide)
        if author:t["from"]={"id":author}
        if parent:t["parent"]={"id":parent}
        return dict(t,**kw)

    def states(self):
        return dict(self.db.execute("select cid,state from events"))

    def test_page_root_and_reply_never_submit_or_recheck(self):
        m=self.m
        items=[self.data(),self.data("b",parent="visitor",can_hide=True,message="",
              attachment=dict(type="share",url="https://bad.org/c",title="Shared"))]
        m.api=Mock(side_effect=items)
        for item in items:
            for _ in range(2):m.visit(Comment(item["id"],self.now,"bad.org","1234_7"))
        self.db.execute("update events set check_at=0")
        m.reconcile()
        self.assertEqual(m.api.call_count,2)
        for call in m.api.call_args_list:
            self.assertIn("from{id}",call.kwargs["fields"])
            self.assertEqual(len(call.args),1)
        self.assertEqual(self.states(),{"a":"own_comment","b":"own_reply"})
        self.assertFalse(m.err)
        rows=review.admin_rows("fb")
        self.assertTrue(all("ticket" not in r for r in rows))
        self.assertEqual(next(r["card"]["title"] for r in rows if r["cid"]=="b"),"Shared")
        m.save(fbcomment(items[0],"1234_7"),"failed","read_error")
        self.assertEqual(self.states()["a"],"own_comment")

    def test_guest_reply_in_page_thread_and_other_page_still_filtered(self):
        m=self.m
        posts=[]
        def api(path,method="GET",**params):
            if method=="POST":
                posts.append((path,params))
                return {"success":True}
            return self.data(path,author={"b":"2345","c":None}[path],parent="a",
                    message="safe.com and https://bad.org",can_hide=True,is_hidden=any(p[0]==path for p in posts))
        m.api=api
        m.apply(fbcomment(self.data(),"1234_7"))
        for cid in ("b","c"):m.visit(Comment(cid,self.now,"https://bad.org","1234_7","a"))
        for author in ("1234","2345"):
            m.visit(fbcomment(self.data(author,author,message="https://sub.safe.com"),"1234_7"))
        self.assertEqual(posts,[("b",{"is_hidden":"true"}),("c",{"is_hidden":"true"})])
        self.assertEqual(self.states(),{"a":"own_comment","b":"verified","c":"verified"})

    def test_missing_permission_is_not_proof_of_ownership(self):
        self.m.api=Mock(return_value=self.data(author=None))
        self.m.visit(Comment("a",self.now,"bad.org","1234_7"))
        self.assertEqual(self.states(),{"a":"failed"})
        self.assertEqual(self.m.err,"cannot_hide")

    def test_second_credential_identifies_page(self):
        m=self.m
        m.creds["b"]="two"
        m.api=Mock(side_effect=[self.data(author=None),{"id":"1234"},self.data(can_hide=True)])
        m.visit(Comment("a",self.now,"bad.org","1234_7"))
        self.assertEqual(self.states(),{"a":"own_comment"})
        self.assertEqual(m.api.call_count,3)

    def test_backfill_and_preserve_existing_receipts(self):
        m=self.worker(backfill.Page)
        m.cutoff=self.now
        for cid in ("a","b","c","d"):
            c=fbcomment(self.data(cid,created_time=self.now-10),"1234_7")
            if cid!="a":m.save(c,{"b":"pending","c":"verified","d":"restoring"}[cid])
            m.apply(c)
        self.assertEqual(self.states(),dict(a="own_comment",b="pending",c="verified",d="restoring"))

    def test_migration_is_scoped_idempotent_and_keeps_original_metadata(self):
        for cid in ("a","b","c","d","e"):
            self.m.save(fbcomment(self.data(cid,parent="a" if cid=="b" else ""),"1234_7"),
                        "failed","hide_permission",900)
        with self.assertRaises(RuntimeError):migration.scope(self.db)
        rows=self.db.execute("""select account,cid,fingerprint,post,parent,domain,updated,published,version
                   from events where cid!='e' order by cid""").fetchall()
        self.db.execute("update events set state='pending' where cid='c'")
        self.db.execute("update events set fingerprint='new' where cid='d'")
        before=self.states()
        counts=dict(own_comment=1,own_reply=1,changed=2)
        self.assertEqual(migration.classify(self.db,rows,False),counts)
        self.assertEqual(self.states(),before)
        self.assertEqual(migration.classify(self.db,rows,True),counts)
        self.assertEqual(migration.classify(self.db,rows,True),dict(already=2,changed=2))
        self.assertEqual(self.states(),dict(a="own_comment",b="own_reply",c="pending",d="failed",e="failed"))
        r=self.db.execute("select reason,updated,version,check_at from events where cid='a'").fetchone()
        self.assertEqual(tuple(r),("hide_permission",rows[0]["updated"],2,0))
