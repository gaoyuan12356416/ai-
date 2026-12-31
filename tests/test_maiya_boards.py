"""Chart -> template -> preview -> frozen batch, with real SQLite and no upstream."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from ai_video_editing.runtime import Fault
from clip_batches import netshort
from clip_batches.api import api
from clip_batches.sources import Sources
from clip_batches.store import Store, normalize

IDS = [str(2137811716128944130+i) for i in range(7)]
ACTOR = dict(tenant_key="testing", user_id="u", name="操作员", admin=False, netshort_library=True)
TEMPLATE = dict(name="麦芽测试", catalog="netshort", product_id=3731, languages=["en"],
                mode="independent", min_seconds=600, max_seconds=1200, style="long",
                free_only=True, distribution="each", enabled=True, intake="auto")


class BoardBatch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.cps = sqlite3.connect(root / "library.sqlite3")
        self.addCleanup(self.cps.close)
        self.cps.executescript("""
          CREATE TABLE catalog(story_id TEXT,language TEXT,status INT,data TEXT,PRIMARY KEY(story_id,language));
          CREATE TABLE toplist_snapshots(board TEXT,day TEXT,attempted_at TEXT,items TEXT,error TEXT);
        """)
        for i,(number,locale) in enumerate([("A(3)","en_US"), ("B","en_US"), ("A(3)","fr_FR"),
                                          ("A(3)","en_US"), ("C","en_US"), ("D","en_US")]):
            status = int(i != 4)
            row = dict(shortPlayId=IDS[i],language=locale,status=status,shortPlayName="Same title",
                       shortPlayLibraryRemark=number,free_chapter_count=0 if i == 5 else 8)
            self.cps.execute("INSERT INTO catalog VALUES(?,?,?,?)", (IDS[i],locale,status,json.dumps(row)))
        self.snapshot("trending", [0,4,1])
        self.snapshot("recommended", [1,0,6])
        self.snapshot("new", [3,5])
        self.lib = netshort.Library(root / "library.sqlite3", Mock())
        p = patch("clip_batches.netshort.library", return_value=self.lib)
        p.start()
        self.addCleanup(p.stop)
        sources = Sources(SimpleNamespace(platform=SimpleNamespace(DB_NAME="test")))
        sources.products = lambda a: ([dict(id=3731, name=netshort.NAME, catalog="netshort")]
                                     if netshort.permitted(a) else []) + [dict(id=1479, name="DW", catalog="dramawave")]
        self.store = Store(root / "batches.sqlite3", sources)

    def snapshot(self, board, indices, day="2026-12-31"):
        rows = [dict(id=IDS[i],position=p+1,title="Same title") for p,i in enumerate(indices)]
        self.cps.execute("INSERT INTO toplist_snapshots VALUES(?,?,?,?,?)",
                         (board,day,day+"T00:15:00Z",json.dumps(rows) if rows else None,"" if rows else "HTTP 403"))
        self.cps.commit()

    def call(self, route, data=None, actor=ACTOR):
        return api(self.store, actor, "GET" if data is None else "POST", route, data or {})

    def test_dedup_counts_and_frozen_submission(self):
        tpl = self.call("/templates", dict(TEMPLATE,boards=["new","trending","recommended","new"],board_count=2))
        self.assertEqual(self.call("/templates")["items"][0]["boards"], ["trending","recommended","new"])
        req = dict(template_id=tpl["id"], version=1, kind="boards")
        p = self.call("/preview",req)
        s = p["board_summary"]
        self.assertEqual((s["unique"],s["unavailable"],s["duplicates"]),(3,2,3))
        a,b,c = p["items"]
        self.assertEqual(a["ranks"],dict(trending=1,recommended=2,new=1))
        self.assertEqual(b["ranks"],dict(trending=3,recommended=1))
        self.assertEqual([x["count"] for x in (a,b,c)], [2,2,0])
        self.assertTrue(c["error"])
        self.assertEqual(a["content_id"], IDS[0])
        self.assertNotIn("source_key",a)
        self.snapshot("trending", [1],"2027-01-01")
        order = dict(operation_id="one",token=p["token"],items=[dict(key=x["key"],count=x["count"]) for x in (a,b)])
        bid = self.call("/batches",order)["id"]
        self.assertEqual(self.call("/batches",order)["id"],bid)
        saved = self.call("/batches/"+bid)
        self.assertEqual(saved["total"],4)
        self.assertEqual(saved["targets"][0]["ranks"],a["ranks"])
        self.assertEqual(len(saved["targets"]),2)
        fresh=self.call("/preview",dict(req,boards=["trending"]))
        self.assertEqual([x["content_id"] for x in fresh["items"]],[IDS[1]])
        self.assertFalse(self.lib.provider.mock_calls)

    def test_board_override_and_manual_order_are_independent(self):
        tpl=self.call("/templates",TEMPLATE)
        req=dict(template_id=tpl["id"],version=1)
        p=self.call("/preview",dict(req,kind="boards",boards=["trending","recommended"],board_count=3))
        self.assertEqual([x["count"] for x in p["items"]],[3,3])
        self.assertNotIn("boards",self.call("/templates")["items"][0])
        edited=self.call("/templates",dict(tpl,boards=["recommended"]))
        manual=self.call("/preview",dict(req,version=2,kind="drama",rows=[dict(id=IDS[0],count=7)]))
        self.assertEqual([x["count"] for x in manual["items"]],[7])
        self.assertNotIn("board_summary",manual)
        self.assertNotIn("boards",self.call("/templates",dict(edited,boards=[])))

    def test_netshort_highlight_is_saveable_with_chart_or_manual_inputs(self):
        from clip_batches import engine, dw_highlight
        for i, (low,high) in enumerate([(None,None),(None,20),(3,None),(75,75),(2700,6000)]):
            spec=dict(TEMPLATE,style="dw_highlight", min_seconds=low, max_seconds=high,
                      boards=["recommended"], board_count=1)
            tpl=self.call("/templates",spec)
            self.assertEqual(tpl["product_id"],3731)
            self.assertTrue(tpl["free_only"])
            self.assertIs(engine._strategy(tpl),dw_highlight)
            req=dict(template_id=tpl["id"],version=tpl["version"])
            p=self.call("/preview",req)
            self.assertTrue(p["items"])
            self.assertEqual(p["items"][0]["episodes"],8)
            draft=self.call("/preview",dict(req,kind="drama",rows=[dict(id=IDS[0],count=1)]))
            self.assertEqual(draft["items"][0]["content_id"],IDS[0])
            bid=self.call("/batches",dict(token=draft["token"],operation_id="direct"+str(i),
                          items=[dict(key=draft["items"][0]["key"],count=1)]))["id"]
            current=self.call("/batches/"+bid)["template"]
            self.assertEqual((current["min_seconds"],current["max_seconds"]),(low,high))
            self.assertEqual(current["style"],"dw_highlight")
        with self.assertRaises(Fault):
            self.call("/templates",dict(spec, free_only=False))

    def test_highlight_opening_is_scoped_to_the_verified_order(self):
        from clip_batches import engine, dw_highlight
        tpl = self.call("/templates", TEMPLATE)
        req = dict(template_id=tpl["id"],version=1,kind="boards",boards=["recommended"],
                   board_count=2,highlight_opening=True,min_seconds=300,max_seconds=1200)
        for bad in [dict(min_seconds=-1),dict(max_seconds=0),dict(min_seconds=600,max_seconds=500)]:
            with self.assertRaises(Fault):
                self.call("/preview", dict(req,**bad))
        p = self.call("/preview",req)
        bid = self.call("/batches",dict(token=p["token"],operation_id="flash",
                         items=[dict(key=x["key"],count=2) for x in p["items"]]))["id"]
        batch = self.call("/batches/"+bid)
        config = batch["template"]
        self.assertEqual((batch["total"],config["min_seconds"],config["max_seconds"]),(4,300,1200))
        self.assertEqual((config["free_only"],config["intake"],config["product_id"]),(True,"auto",3731))
        self.assertIs(engine._strategy(config),dw_highlight)
        saved = self.call("/templates")["items"][0]
        self.assertEqual(saved["min_seconds"],600)
        self.assertIsNone(engine._strategy(saved))
        for bad in [dict(style="hook",min_seconds=30,max_seconds=60),
                    dict(product_id=1479,catalog="dramawave")]:
            other = self.call("/templates",dict(TEMPLATE,**bad))
            with self.assertRaises(Fault) as caught:
                self.call("/preview",dict(req,template_id=other["id"]))
            self.assertEqual(caught.exception.code,"highlight")

    def test_language_distribution_and_last_good(self):
        self.snapshot("recommended", [], "2027-01-01")
        for dist,counts in (("each",[3,3]),("total",[2,1])):
            tpl=self.call("/templates",dict(TEMPLATE,boards=["trending","recommended"],board_count=3,
                                             languages=["en","fr"],distribution=dist))
            result=self.call("/preview",dict(template_id=tpl["id"],version=1))
            self.assertEqual(result["board_summary"]["snapshots"][1]["error"],"HTTP 403")
            first=[x for x in result["items"] if x["id"]=="A(3)"]
            self.assertEqual([x["content_id"] for x in first],[IDS[0],IDS[2]])
            self.assertEqual([x["count"] for x in first],counts)

    def test_invalid_scopes_empty_snapshot_and_no_custom_ids(self):
        other=dict(TEMPLATE,product_id=1479,catalog="dramawave")
        with self.assertRaises(Fault):
            normalize(dict(other,boards=["new"]))
        for template in (other,TEMPLATE):
            tpl=self.call("/templates",template)
            req=dict(template_id=tpl["id"],version=1,kind="boards",boards=["trending"])
            if template is other:
                with self.assertRaises(Fault):
                    self.call("/preview",req)
        for changes in [dict(boards=[]),dict(boards=["nonsense"]),dict(board_count=0),
                        dict(board_count=True),dict(rows=[dict(id=IDS[0],count=1)])]:
            with self.assertRaises(Fault):
                self.call("/preview",dict(req,**changes))
        with self.assertRaises(Fault):
            self.call("/preview",req,dict(ACTOR,netshort_library=False))
        self.cps.execute("DELETE FROM toplist_snapshots WHERE board='trending'")
        self.cps.commit()
        self.assertEqual(self.call("/preview",req)["token"],"")
        p=self.call("/preview",dict(req,boards=["trending","recommended"]))
        self.assertEqual(len(p["items"]),2)
        self.assertFalse(p["board_summary"]["snapshots"][0]["updated"])
