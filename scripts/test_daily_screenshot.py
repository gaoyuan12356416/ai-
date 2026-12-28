"""Offline regression tests: no API calls, image generation, or live database."""
import concurrent.futures
import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features import daily_screenshot as daily, screenshot_products as products
from features import cover_material_source as material
from scripts import auto_submit_cover_synthesis as run
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops/popkon-wowio-covers"))
import daily as timer


def row(cid, spend, roas=0):
    return dict(content_id=str(cid), spend=str(spend), af_roas0=str(roas),
                drama_name="title"+str(cid), language="en", cover="https://img.popkondramacdn.com/a?private")


class Daily(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "jobs.db"
        self.dbexec("CREATE TABLE drama_screenshot_job(app_id TEXT, content_id TEXT, created_at TEXT, status TEXT)")
        with contextlib.closing(sqlite3.connect(self.root / "upload.sqlite3")) as con:
            con.execute("CREATE TABLE uploads(source_json TEXT)")
        self.rows = [row(1, 5100), row(2, 3100, 9), row(3, 2900, 5),
                     row(4, 1000, 45), row(5, 150, 78), row(6, 0.02, 500)]
        self.fetch = Mock(side_effect=lambda a: self.rows)
        self.post = Mock(side_effect=lambda url, token, aid, cid, timeout: (202, {"job_id": aid+"-"+cid}))
        self.day = Mock(return_value="2026-12-28")
        self.probe = Mock(return_value="")
        for ctx in [patch.dict(os.environ, {"AI_COVER_SOURCE_ROOT": str(self.root)}, clear=True),
                    patch.object(daily, "today", self.day), patch.object(daily, "source_problem", self.probe)]:
            ctx.start()
            self.addCleanup(ctx.stop)

    def dbexec(self, sql, *p):
        with contextlib.closing(sqlite3.connect(self.db)) as con:
            con.execute(sql, p)
            con.commit()

    def args(self, product="popkon", dry=False):
        a = run.build_parser().parse_args(["--profile", product, "--date", "2026-12-27",
                    "--db-path", str(self.db), "--submit-delay", "0"])
        a.dry_run = dry
        return run.profile_args(a, next(p for p in products.AUTO_PROFILES + products.DAILY_PROFILES if p["name"] == product))

    def batch(self, product="popkon", dry=False):
        return daily.run_daily(self.args(product, dry), self.fetch, lambda: "fixture", self.post)

    def test_rank_and_skip_bad_sources_without_spending_quota(self):
        self.probe.side_effect = lambda r: "cover_http_403" if r["content_id"] == "1" else ""
        out = self.batch(dry=True)
        self.assertEqual([(x["content_id"], x["reason"]) for x in out["preview"]],
                         [("4","both"), ("2","spend"), ("5","roas")])
        self.assertEqual(len(out["skipped"]), 1)
        self.assertNotIn("private", json.dumps(out))
        self.assertFalse((self.root / "daily-submissions.sqlite3").exists())
        self.post.assert_not_called()

    def test_usable_large_covers_preferred_without_rejecting_small_only_catalogue(self):
        self.probe.side_effect = lambda r: "thumbnail" if r["content_id"] == "1" else ""
        out = self.batch(dry=True)
        self.assertNotIn("1", [r["content_id"] for r in out["preview"]])
        self.assertEqual(out["skipped"],[dict(content_id="1",reason="prefer_larger_cover")])
        self.rows = self.rows[:1]
        self.assertTrue(self.batch(dry=True)["preview"][0]["thumbnail"])

    def test_all_strict_beat_fallback_and_old_jobs_skip_across_midnight(self):
        self.rows.extend([row(7, 1100, 50), row(8, 2000, 46)])
        self.assertEqual([x["content_id"] for x in self.batch()["submitted"]], ["8","7","4"])
        self.assertEqual(self.batch()["submitted_count"], 0)
        self.assertEqual(self.batch("wowio")["submitted_count"], 3)
        self.day.return_value = "2026-12-29"
        self.assertEqual([x["content_id"] for x in self.batch()["submitted"]], ["1","2","5"])

    def test_utc_boundary_all_states_and_deleted_job_receipt(self):
        for i,stamp,state in [(1, "2026-12-27 15:59:59", "failed"),
                              (2, "2026-12-27 16:00:00", "queued"),
                              (3, "2026-12-28 15:59:59", "done")]:
            self.dbexec("INSERT INTO drama_screenshot_job VALUES('3434',?,?,?)",str(i),stamp,state)
        source = dict(app_id=3434, content_id="5", source_kind="screenshot", generated_at="2026-12-20 03:07:08")
        with contextlib.closing(sqlite3.connect(self.root / "upload.sqlite3")) as con:
            con.execute("INSERT INTO uploads VALUES(?)",(json.dumps(source),))
            con.commit()
        out = self.batch()
        self.assertEqual((out["today_used"],out["submitted_count"],out["skipped_existing_count"]), (2,1,4))
        self.assertEqual(out["submitted"][0]["content_id"],"4")
        self.assertEqual(self.batch()["reason"],"daily_limit_reached")
        self.assertEqual(self.fetch.call_count, 1)

    def test_manual_admission_during_cover_lookup(self):
        def incoming(a):
            for cid in ("9", "10", "11"):
                self.dbexec("INSERT INTO drama_screenshot_job VALUES('3434',?,'2026-12-28 03:01:00','queued')", cid)
            return self.rows
        self.fetch.side_effect = incoming
        self.assertEqual(self.batch()["submitted_count"],0)
        self.post.assert_not_called()

    def test_unknown_only_reserves_one_slot_reconciled_by_native_task(self):
        self.post.side_effect = [TimeoutError(),(202,{"job_id":"j1"}),(202,{"job_id":"j2"})]
        out = self.batch()
        self.assertEqual((out["failed_count"],out["submitted_count"]),(1,2))
        self.assertEqual(self.batch()["unresolved_ids"],["4"])
        self.dbexec("INSERT INTO drama_screenshot_job VALUES('3434','4','2026-12-28 08:00:00','done')")
        again = self.batch()
        self.assertNotIn("unresolved_ids",again)
        self.assertEqual(again["today_used"],3)
        self.assertEqual(self.post.call_count,3)

    def test_subsequent_run_fills_only_missing_slots_and_rejects_duplicates(self):
        self.rows = self.rows[:1] * 2
        self.assertEqual(self.batch()["submitted_count"],1)
        self.rows = [row(i, 120+i) for i in range(1, 12)]
        self.assertEqual(self.batch()["submitted_count"],2)
        self.assertEqual(self.batch()["submitted_count"],0)

    def test_no_concurrent_overfill(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            counts = list(pool.map(lambda _: self.batch()["submitted_count"], range(2)))
        self.assertEqual(sorted(counts), [0, 3])

    def test_profiles_share_native_dispatch_and_keep_existing_rules(self):
        self.assertEqual([p['name'] for p in products.AUTO_PROFILES], ['dramawave','moboreels','moboshort'])
        self.assertEqual([p['name'] for p in products.DAILY_PROFILES], ['popkon','wowio'])
        for name in ("popkon", "wowio"):
            a = self.args(name)
            with patch.object(run, "fetch_candidates", self.fetch), patch.object(run, "api_token", return_value="fixture"), \
                 patch.object(run, "submit_job", self.post):
                self.assertEqual(run.run_product(a)["submitted_count"], 3)
            self.assertEqual(material.PRODUCTS[int(a.target_app_id)], a.product)
        self.assertIsNone(products.get_product("3549"))
        for name, count in (("moboreels",5),("moboshort",5),("dramawave",6)):
            with patch.object(run,"fetch_candidates",self.fetch), patch.object(run,"existing_jobs",return_value={}):
                self.assertEqual(run.run_product(self.args(name,True))["selected_count"],count)
        self.assertEqual((self.args("dramawave").min_spend,self.args("dramawave").min_roas),(1000,45))

    def test_timer_uses_native_actor_and_waits_for_receipts(self):
        actor = object()
        app = Mock()
        worker = Mock()
        worker.name = "screenshot-job-test"
        def submit(payload, session):
            self.assertIs(session, actor)
            return {"job_id":payload["app_id"] + "-" + payload["content_id"]}
        app.submit_screenshot_job.side_effect = submit
        app.fetch_screenshot_job_row.side_effect = lambda j: {"status":"done" if worker.join.called else "queued"}
        args = self.args()
        with patch.object(run,"build_parser") as parser, patch.object(run, "fetch_candidates", self.fetch), \
             patch.object(timer, "report"), patch.object(timer.threading,"enumerate",return_value=[worker]):
            parser.return_value.parse_args.return_value = args
            self.assertEqual(timer.schedule(app, actor, run, daily, False),0)
            app.submit_screenshot_job.assert_not_called()
            worker.join.reset_mock()
            self.assertEqual(timer.schedule(app, actor, run, daily, True),0)
            worker.join.assert_called_once()
            self.assertEqual(timer.schedule(app, actor, run, daily, True),0)
            self.assertEqual(app.submit_screenshot_job.call_count,6)
            self.assertEqual(app.append_audit_log.call_count,6)
            self.assertEqual(app.fetch_screenshot_job_row.call_count,6)

    def test_timer_isolates_products_and_never_reposts_unknown(self):
        app = Mock()
        app.submit_screenshot_job.side_effect = [RuntimeError(), {"job_id":"2"}, {"job_id":"3"}]
        app.fetch_screenshot_job_row.return_value = {"status":"done"}
        args = self.args()
        with patch.object(run,"build_parser") as parser, patch.object(run, "fetch_candidates",
                  side_effect=[ValueError(),self.rows,self.rows[:0]]) as fetch, patch.object(timer,"report"):
            parser.return_value.parse_args.return_value = args
            self.assertEqual(timer.schedule(app, object(), run, daily, True),1)
            self.assertEqual(timer.schedule(app, object(), run, daily, True),0)
            self.assertEqual(app.submit_screenshot_job.call_count,3)
            self.assertEqual(fetch.call_count,3)
            self.assertEqual(self.batch("wowio")["unresolved_ids"], ["4"])

    def test_sql_scope_source_type_and_latest_match(self):
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.create_function("IF",3,lambda c,a,b:a if c else b)
            db.executescript("""
            CREATE TABLE ads_custom_source_insight(product, dt, platform, data_source_id, spend REAL, af_installs, af_revenue0 REAL, revenue REAL);
            CREATE TABLE ads_drama_resource(app_id,content_id,name,cover,language,type,updated_at,id);
            INSERT INTO ads_custom_source_insight VALUES
              ('Wowio','2026-12-27','0','111',700,2,350,0),('Wowio','2026-12-27','0','111',400,1,200,0),
              ('Wowio','2026-12-27','0','222',3000,1,100,0),('Wowio','2026-12-26','0','111',300,1,10,0),
              ('Wowio','2026-12-27','1','111',300,1,10,0),('Popkon-Dramas','2026-12-27','0','111',8000,1,0,0);
            INSERT INTO ads_drama_resource VALUES
              ('3613','111','old','o','en',1,1,1),('3613','111','new','n','en',1,2,1),
              ('3613','222','wrong','x','en',2,3,1),('3434','222','foreign','x','en',1,5,1);
            """)
            def sql(q,timeout,columns):
                q = re.sub(r'\x60[^\x60]+\x60\.\x60([^\x60]+)\x60', r'\1', q)
                q = re.sub(r' FORCE INDEX \(pss\)', '',q)
                return [dict(zip(columns, r)) for r in db.execute(q)]
            with patch.object(run,"run_mysql",side_effect=sql):
                results = run.fetch_candidates(self.args("wowio"))
            self.assertEqual(len(results),1)
            self.assertEqual((results[0]["drama_name"],results[0]["spend"],results[0]["af_roas0"]),("new",1100,50))


if __name__ == "__main__":
    unittest.main()
