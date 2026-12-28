import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ai_video_editing.runtime import Runtime, Fault, owner
from clip_batches import extra_render


class ExtraRenderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rt = Runtime(tmp.name)
        actor = dict(tenant_key='team', user_id='7')
        who = owner(extra_render.editor_actor(actor))
        self.ids = ['at_'+str(i)*32 for i in range(4)]
        with self.rt.db(True) as db:
            db.executescript("""CREATE TABLE batches(id,actor,created);
                CREATE TABLE targets(id,batch,done);
                CREATE TABLE outputs(id,target);""")
            db.execute("INSERT INTO batches VALUES('chosen',?,1)", (json.dumps(actor),))
            db.execute("INSERT INTO batches VALUES('other',?,2)", (json.dumps(actor),))
            for i, tid in enumerate(self.ids):
                db.execute("INSERT INTO targets VALUES(?,?,0)",(i,'other' if i==0 else 'chosen'))
                db.execute("INSERT INTO outputs VALUES(?,?)",(tid,i))
                db.execute("""INSERT INTO tasks
                    (id,owner,project,version,unit_id,unit_data,status,created,lease)
                    VALUES (?,?,?,1,'unit','{}',?,?,?)""",
                    (tid,'other' if i==1 else who,tid,'running' if i==2 else 'queued',i,'active' if i==2 else ''))

    def test_exclusive_scope(self):
        job = extra_render.claim(self.rt,self.rt,'chosen')
        self.assertEqual(self.ids[3],job['id'])
        self.assertIsNone(extra_render.claim(self.rt,self.rt,'chosen'))
        with self.rt.db() as db:
            self.rt.leased(db,job['id'],job['lease'])
            self.rt.leased(db,self.ids[2],'active')
            self.assertEqual(2,db.execute("SELECT count(*) FROM tasks WHERE status='queued'").fetchone()[0])

    def test_fifo_skips_foreign_owner_and_inflight_even_if_newer_queued_first(self):
        job = extra_render.claim(self.rt, self.rt, "fifo")
        self.assertEqual(self.ids[3], job["id"])
        self.assertEqual(self.ids[0], extra_render.claim(self.rt, self.rt, "fifo")["id"])
        self.assertIsNone(extra_render.claim(self.rt, self.rt, "fifo"))
        with self.rt.db() as db:
            self.rt.leased(db, self.ids[2], 'active')

    def test_auth_and_route_boundary(self):
        server = SimpleNamespace(runtime=self.rt,worker_token='test',render_batch='chosen',
                                 coordinator=SimpleNamespace(store=self.rt))
        h = Mock(server=server,headers={},command='POST')
        with self.assertRaises(Fault):
            extra_render.dispatch(h,'/claim')
        h.headers = {'Authorization':'Bearer test'}
        for p in ('/uploads/claim', '/tasks/'+self.ids[3]+'/attach-output',
                  '/tasks/'+self.ids[0]+'/heartbeat', '/tasks/'+self.ids[3]+'/output-location'):
            with self.assertRaises(Fault):
                extra_render.dispatch(h,p)
        h.internal.assert_not_called()
        path = '/tasks/'+self.ids[3]+'/heartbeat'
        extra_render.dispatch(h,path)
        h.internal.assert_called_once_with('/internal'+path)
