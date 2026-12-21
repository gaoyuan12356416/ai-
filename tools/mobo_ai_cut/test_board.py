import datetime as dt
from collections import Counter, defaultdict
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from common import TZ, save
from cut_report import board_status, slots
from production import board_jobs, choose, backoff
from selection import update_board, recommendations, refresh, rank_pool
from publish import board_groups
import owner


CLOCK = dt.datetime(2026, 12, 22, 8, 25, tzinfo=TZ)
DAY = str(CLOCK.date())


def snapshot(*pairs):
    return dict(query_date=DAY, project_type=2, page_index=1, total=len(pairs),
                source_total=len(pairs), fetched_at=CLOCK.isoformat(),
                list=[dict(story_id=sid, resource_id=code) for sid, code in pairs])


def row(sid, code, lang="en"):
    return dict(sid=sid, resource=code, rec_day=DAY, rec_resource=code, lang=lang, pay=9)


class DailyRanking(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name)/"days"/"20261222"
        self.rt = Mock()
        self.rt.q.return_value = []
        with patch.object(owner,"ROOT",Path(temp.name)):
            self.meta = owner.frozen_day(self.rt, self.d)
        self.capacity = dict(x=dict(en=20), fb=dict(en=50))
        self.plan = [row("1","M"),row("2","N"),row("3","N","fr"),row("4","N","ja"),row("5","Z")]
        self.update(("1","M"),("2","N"),("3","N"),("4","N"))

    def update(self, *pairs):
        self.rt.ct.recommendations.return_value = snapshot(*pairs)
        update_board(self.meta, *recommendations(self.rt, DAY, CLOCK))

    def jobs(self, ready=(), active=()):
        return board_jobs(self.d,self.plan,ready,{},self.capacity,self.meta,active)

    def test_intraday_additions_only(self):
        self.assertEqual(self.meta["resources"], {"M":2, "N":3})
        self.update(("4","N"),("6","N"),("5","Z"),("7",""))
        self.assertEqual(self.meta["target"],7)
        self.assertEqual(self.meta["unmapped"],["7"])
        self.update(("7","U"),("1","M"))
        self.assertEqual(self.meta["target"],9)
        self.assertEqual(self.meta["unmapped"],[])
        self.assertEqual(self.rt.ct.recommendations.call_args.args[0]["project_type"],2)
        self.update(*[(str(i),str(i)) for i in range(100,130)])
        self.assertEqual(self.meta["target"],69)

    def test_missing_feed_never_seeds_from_revenue_or_another_day(self):
        for fields in (dict(query_date="2026-12-21"),dict(fetched_at="2026-12-21T12:00:00+08:00"),
                       dict(project_type=1),dict(source_total=8),dict(resource_mapping_error="retry")):
            self.rt.ct.recommendations.return_value = dict(snapshot(("1","M")), **fields)
            with self.assertRaises(ValueError):
                refresh(self.rt,self.d,self.meta,{},CLOCK)
        self.assertFalse((self.d/"queue.json").exists())
        self.rt.ct.recommendations.return_value = snapshot()
        self.assertEqual(refresh(self.rt,self.d,dict(board_day=DAY),{},CLOCK),[])
        self.rt.cat.db.read_catalog_ids.assert_not_called()

    def test_paid_history_and_yesterdays_recommendation_are_not_candidates(self):
        catalog = {sid:dict(story_id=sid,lang_id=3,is_show=1,story_name="title",payepisfrom=7)
                   for sid in ("1","2","3")}
        feeds = [{"1":dict(spend7=5000), "2":dict(rec_age=1), "3":dict(rec_age=0,rec_resource="M")}]
        self.assertEqual([r["sid"] for r in rank_pool(catalog, feeds, {}, CLOCK)], ["3"])

    def test_new_ranking_preserves_existing_positions(self):
        meta=dict(board_day=DAY)
        self.rt.ct.recommendations.return_value = snapshot(("1","M"))
        self.rt.cat.db.read_catalog_ids.side_effect = lambda ids:{
            sid:dict(story_id=sid,lang_id=3,is_show=1,story_name="title",payepisfrom=6) for sid in ids}
        with patch("selection.variants",side_effect=lambda db,m:m["listed"]),              patch("selection.ads",return_value=({"9":{"spend7":5000}},{})),              patch("selection.metrics",autospec=True,side_effect=TimeoutError),              patch("mobo_editor.selection",side_effect=lambda d,p:p):
            first=refresh(self.rt,self.d,meta,{},CLOCK)
            self.assertEqual([r["sid"] for r in first],["1"])
            self.rt.ct.recommendations.return_value = snapshot(("2","N"),("1","M"))
            plan=refresh(self.rt,self.d,meta,{},CLOCK)
            self.assertEqual([r["sid"] for r in plan],["1","2"])
            self.assertEqual(plan[0],first[0])
            self.assertEqual(len(refresh(self.rt,self.d,meta,{},CLOCK)),2)

    def test_repeat_story_resume_backoff_and_daily_limit(self):
        got=[]
        initial=self.jobs()
        self.assertEqual({j["row"]["sid"] for j in initial},{"1","2"})
        a=choose(initial,set(),5,Counter(),self.capacity,1)
        self.assertEqual(len(self.jobs(active=[a])),1)
        resumed=choose(self.jobs(),set(),5,Counter(),self.capacity,2)
        self.assertEqual((resumed["number"],resumed["root"]),(a["number"],a["root"]))
        save(a["root"]/"v1/plan.json",{})
        backoff(a,[], "capacity",True)
        self.assertEqual(choose(self.jobs(),set(),5,Counter(),self.capacity,3)["row"]["sid"],"2")
        for _ in range(5):
            job=choose(self.jobs(got),{s["number"] for s in got},5,Counter(),self.capacity,10**12)
            got.append(dict(number=job["number"],row=job["row"],state="uncertain",root=job["root"]))
        self.assertEqual([s["row"]["take"] for s in got],[1,1,2,2,3])
        self.assertEqual(len({s["root"] for s in got}),5)
        self.assertFalse(self.jobs(got))
        self.assertEqual(board_status(self.meta,got)["below_two"],["M","N"])
        for item in got:
            item["state"]="verified"
        self.assertEqual(board_status(self.meta,got)["below_two"],[])

    def test_failed_versions_use_only_same_resource(self):
        save(self.d/"rejects/1.json",{})
        save(self.d/"unavailable/2.json",{})
        self.assertEqual([j["row"]["sid"] for j in self.jobs()],["3"])
        self.plan.append(row("8","M","ja"))
        self.assertEqual({j["row"]["sid"] for j in self.jobs()},{"3","8"})

    def test_multiple_handoffs_freeze_unknown_and_excluded_ids(self):
        data=[(i,str(i),"17") for i in range(1,206)]
        save(self.d/"meta.json",dict(target=206,board_day=DAY))
        self.assertFalse(board_groups(self.d,"fb",data,CLOCK))
        save(self.d/"meta.json",dict(target=205,board_day=DAY))
        groups=board_groups(self.d,"fb",data,CLOCK)
        self.assertEqual([len(rows) for _,rows in groups],[200,5])
        save(self.d/"handoff-D-fb.json",dict(ids=["1"],excluded=["2"],invalid=["3"],started="yes"))
        groups=board_groups(self.d,"fb",data,CLOCK)
        self.assertEqual([key for key,_ in groups],["","-2","-3"])
        self.assertEqual(groups[1][1][0][1],"4")
        self.assertEqual(sum(len(rows) for _,rows in groups),len(data))
        self.assertEqual(board_groups(self.d,"x",data,CLOCK)[0][1][0][1],"1")

    def test_owner_repeated_takes_and_legacy_resumption(self):
        history=defaultdict(list)
        delivered=[]
        def submit(fn, job, prior, meta):
            sid=job["row"]["sid"]
            delivered.append((sid,len(prior),len(job["row"]["other_edits"])))
            f=Future()
            f.set_result(("ok",dict(row=job["row"],number=job["number"],state="verified",
                                     qa=dict(sha=str(job["number"])),cut=dict(angle="a",payoff="b"),mark=dict(rubric=[95]))))
            return f

        save(self.d/"queue.json",self.plan)
        with patch("owner.past",return_value=history),patch("owner.ProcessPoolExecutor") as executor,              patch("owner.now",return_value=CLOCK+dt.timedelta(days=1)),patch("owner.verdict",return_value=True),              patch("owner.reconcile_day"),patch("owner.export"),patch("production.reach",return_value=self.capacity),              patch("owner.shutil.disk_usage",return_value=Mock(free=100*1024**3)),patch("owner.note"):
            executor.return_value.__enter__.return_value.submit.side_effect=submit
            owner.work(self.rt,None,self.d,self.meta,10**12)
        self.assertEqual(len(delivered),5)
        self.assertIn(("1",1,1),delivered)
        self.assertIn(("4",0,2),delivered)
        self.assertEqual(len(slots(self.d)),5)
        previous=dict(tag="CODEX_MOBO_20261222_D",target=50,prior_today=0)
        save(self.d/"meta.json",previous)
        self.assertEqual(owner.frozen_day(self.rt,self.d),previous)
