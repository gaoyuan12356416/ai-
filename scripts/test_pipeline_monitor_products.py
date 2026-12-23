import contextlib
import json
import datetime as dt
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from features.pipeline_dispatch import monitor, views, monitor_sources
from features.pipeline_dispatch.adapters import AdapterRegistry, LedgerAdapter, LedgerSpec
from features.pipeline_dispatch.core import DispatchStore, stamp
from features.pipeline_dispatch.service import Coordinator
from features.pipeline_dispatch.monitor_refresh import ScheduledSnapshots


class Products(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.now = dt.datetime(2026, 12, 23, 10, tzinfo=dt.timezone.utc)
        self.store = DispatchStore(root / "jobs.db", lambda: self.now)
        self.actor = dict(is_admin=True, allowed_channels=["fb", "tt", "youtube", "x"])
        self.db = root / "native.db"
        self.store.monitor_sources = monitor_sources.MonitorSources(
            dict(fb=self.db, youtube=self.db, tt_promotion=self.db))
        for ch in self.actor["allowed_channels"]:
            self.store.source_health(ch, "auto")
        with contextlib.closing(sqlite3.connect(self.db)) as c:
            c.executescript("""
                CREATE TABLE fb_auto_run(id INTEGER PRIMARY KEY,config_json TEXT);
                INSERT INTO fb_auto_run VALUES(1,'{"material_products":["MoboShort"],"product":"Dramawave"}');
                INSERT INTO fb_auto_run VALUES(2,'{"material_products":["Dramawave"]}');
                CREATE TABLE fb_auto_task(id INTEGER PRIMARY KEY,run_id INTEGER,moboreels_json TEXT,
                    status TEXT,unknown_outcome INTEGER,graph_post_id TEXT,page_id TEXT,completed_at_utc TEXT);
                INSERT INTO fb_auto_task VALUES(1,1,'{"link":{}}','published',0,'111','page','2026-12-23T03:00:00Z');
                INSERT INTO fb_auto_task VALUES(2,2,'{}','published',0,'222','page','2026-12-23T03:00:00Z');
                CREATE TABLE fb_video_task(task_id TEXT PRIMARY KEY,snapshot_json TEXT,status TEXT,unknown_outcome INTEGER,
                    graph_post_id TEXT,updated_at_utc TEXT);
                INSERT INTO fb_video_task VALUES('x','{"material":{"source_product":"社媒moboreel"}}','published',0,
                    '333','2026-12-23T03:00:00Z');
                CREATE TABLE youtube_auto_preparation(id TEXT,body TEXT);
                INSERT INTO youtube_auto_preparation VALUES('y','{"material":{"promotion_provider":"moboreels"}}');
                CREATE TABLE drama_youtube_publish(id INTEGER,preparation_id TEXT);
                INSERT INTO drama_youtube_publish VALUES(5,'y');
                CREATE TABLE tt_auto_task(id INTEGER PRIMARY KEY, created_at TEXT,updated_at TEXT,selected_at_utc TEXT,
                    prepared_at_utc TEXT,finished_at_utc TEXT,claim_phase TEXT,publish_attempt_count INTEGER,
                    status TEXT,published_at_utc TEXT,owner TEXT,privacy TEXT,publish_id TEXT,unknown_outcome INTEGER);
                CREATE VIEW tt_promotion_report_task AS SELECT id, owner template_creator_user_id,'tenant' template_tenant,
                    'acct' account_username, '' account_display_name, created_at scheduled_at_utc,
                    published_at_utc,status,privacy privacy_level,publish_id,unknown_outcome,'' error_code FROM tt_auto_task;
                CREATE TABLE social_fb_feed(epoch TEXT);
                INSERT INTO social_fb_feed VALUES('v1');
                CREATE TABLE social_fb_changes(seq INTEGER PRIMARY KEY,site TEXT,kind TEXT,ref TEXT);
                CREATE TABLE fb_auto_publish_ledger(task_id INTEGER PRIMARY KEY,graph_post_id TEXT,page_id TEXT,
                    status TEXT,unknown_outcome INTEGER);
                INSERT INTO fb_auto_publish_ledger VALUES (1,'111','page','published',0),(2,'222','page','published',1);
                INSERT INTO social_fb_changes VALUES(9,'2049','task','1'),(10,'2049','task','2'),(11,'2310','task','x');
            """)

    def pub(self, key, when, status="published"):
        channel, family, source_id = key.split(":")
        job = self.store.offer(dict(source_key=key, channel=channel, family=family, stage="publish",
                                    source_id=source_id, status=status, finished_at=stamp(when),
                                    owner_tenant_key="tenant",owner_user_id="u",required_module="tt_posts" if channel=="tt" else "fb_page_posts"))
        self.store.record_publication(job["id"],dict(source_key=key,publish_id="post"+key,published_at=stamp(when)),True)

    def add_tt(self, num, post, user="u", public=True, unknown=False, hours=0):
        when = stamp(self.now - dt.timedelta(hours=hours))
        with contextlib.closing(sqlite3.connect(self.db)) as c, c:
            c.execute("INSERT INTO tt_auto_task VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (num,when,when,when,when,when,"",1,"published",when,user,
                       "PUBLIC_TO_EVERYONE" if public else "SELF_ONLY",post,int(unknown)))

    def query(self, view="summary", actor=None, **filters):
        return views._query_snapshot(self.store, view, actor or self.actor, filters)

    def test_midnights_and_filter_contract(self):
        self.assertEqual(monitor.filters_from_query("timezone=UTC&product=mobo")["timezone"],"UTC")
        for q in ("timezone=local","product=all&product=mobo","product=xxx"):
            with self.assertRaises(monitor.MonitorError):
                monitor.filters_from_query(q)
        self.now = self.now.replace(hour=15,minute=59,second=59)
        snap = ScheduledSnapshots(self.store, views._query_snapshot)
        for hour, expires in ((15,"Asia/Shanghai"),(23,"UTC")):
            self.now = self.now.replace(hour=hour)
            for zone in ("Asia/Shanghai","UTC"):
                entry = snap._entry("summary",self.actor,dict(timezone=zone))
                entry.data = {"generated_at":stamp(self.now)}
                self.now += dt.timedelta(seconds=2)
                self.assertEqual(snap._age(entry)>60,zone==expires)
                self.now -= dt.timedelta(seconds=2)

    def test_receipts_and_product_partition(self):
        self.pub("fb:auto:1",self.now,"unknown")
        self.pub("fb:auto:2",self.now)
        self.pub("fb:video:x",self.now)
        self.pub("youtube:publish:5",self.now)
        self.pub("x:queue:1",self.now-dt.timedelta(hours=12))
        self.add_tt(1,"a")
        self.add_tt(2,"b",hours=12)
        self.assertEqual(self.query()["totals"]["published"],7)
        self.assertEqual(self.query(timezone="UTC")["totals"]["published"],5)
        for product, count in (("mobo",3),("dramawave",2)):
            params = dict(timezone="UTC",product=product)
            self.assertEqual(self.query(**params)["totals"]["published"],count)
            tasks = self.query("tasks",status="published",**params)
            self.assertEqual(tasks["total"],count)
            self.assertTrue(all(t["product"]==product and t["published_at"] for t in tasks["items"]))
            self.assertTrue(all(t["product"]==product for t in self.query("tasks",**params)["items"]))
        self.assertEqual(len(self.store.recent_fb_reconciliations()),1)

    def test_promotion_scope_and_duplicate_publications(self):
        self.add_tt(1,"same")
        self.add_tt(2,"same")
        self.add_tt(3,"private",public=False)
        self.add_tt(4,"pending",unknown=True)
        self.add_tt(5,"other","v")
        self.pub("tt:queue:1",self.now)
        actor = dict(is_admin=False,allowed_channels=["tt"],allowed_modules=["tt_promotion_auto"],
                     user_id="u",tenant_key="tenant")
        self.assertEqual(self.query(actor=actor)["totals"]["published"],1)
        self.assertEqual(self.query("tasks",actor,status="unknown")["total"],1)
        self.assertEqual(self.query("tasks",dict(actor,tenant_key="other"))["total"],0)
        self.assertEqual(self.query("tasks",actor,host_id="cpu-main")["total"],0)
        other = self.query("tasks",dict(actor,allowed_modules=["tt_posts"]))
        self.assertEqual([r["source_key"] for r in other["items"]],["tt:queue:1"])
        self.assertEqual(self.query()["totals"]["published"],3)
        with contextlib.closing(self.store.connect()) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM pipeline_job").fetchone()[0],1)

    def test_read_only_wal_mount_and_checkpoint_race(self):
        self.add_tt(7, "one")
        native = monitor_sources.reader
        def readonly(path):
            if Path(path).resolve() == self.db.resolve():
                raise sqlite3.OperationalError("unable to open database file")
            return native(path)
        with patch.object(monitor_sources, "reader", side_effect=readonly):
            self.assertEqual(self.query(channel="tt")["totals"]["published"],1)
            with patch.object(monitor_sources, "_checkpoint_identity",
                              side_effect=[(1,2,3,4,5),None]):
                data = self.query(channel="tt")
                self.assertTrue(data["stale"])
                self.assertEqual(data["sources"][-1]["state"],"unavailable")
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE tt_auto_task SET unknown_outcome=1")
            db.commit()
            with patch.object(monitor_sources.shutil,"copyfile",side_effect=AssertionError):
                self.assertEqual(self.query(channel="tt")["totals"]["published"],0)

    def test_independent_cursors(self):
        for n in range(1,6):
            self.add_tt(n,str(n),hours=n)
            self.pub("x:queue:"+str(n),self.now)
        cursor, identities = "", []
        for _ in range(12):
            data = self.query("tasks",limit=2,cursor=cursor)
            self.assertEqual(data["total"],15)
            identities.extend((r["source_key"],r["stage"]) for r in data["items"])
            cursor = data["next_cursor"]
            if not cursor:
                break
        self.assertEqual(len(identities),15)
        self.assertEqual(len(set(identities)),15)

    def test_fb_change_cursor_requires_matched_evidence(self):
        a = LedgerAdapter(LedgerSpec("fb","auto",str(self.db),"fb_auto_task"))
        b = LedgerAdapter(LedgerSpec("fb","video",str(self.db),"fb_video_task",identity="task_id"))
        registry = AdapterRegistry([a,b])
        owner = Coordinator(self.store,registry,internal_token="a"*32,master_key="b"*32)
        for key in ("fb:auto:1","fb:auto:2","fb:video:x"):
            channel, family, source_id = key.split(":")
            self.store.offer(dict(source_key=key,channel=channel,family=family,source_id=source_id,
                                  stage="publish",status="unknown",required_module="fb_page_posts"))
        for adapter in (a,b):
            owner.collect_fb_receipts(adapter)
        self.assertEqual(self.query()["totals"]["published"],2)
        registry.restore_cursors(json.loads(json.dumps(registry.export_cursors())))
        with contextlib.closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE fb_auto_publish_ledger SET unknown_outcome=0 WHERE task_id=2")
            c.execute("UPDATE social_fb_changes SET seq=12 WHERE ref='2'")
        self.assertTrue(owner.collect_fb_receipts(a,1))
        self.assertFalse(owner.collect_fb_receipts(a,1))
        self.assertEqual(self.query()["totals"]["published"],3)
        with contextlib.closing(self.store.connect()) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM pipeline_job WHERE status='unknown'").fetchone()[0],3)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM pipeline_operation").fetchone()[0],0)
