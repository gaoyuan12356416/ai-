import contextlib
import shutil
import subprocess
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from common import save, load
import director
import owner
import preflight
import production


def rejected(sid="1", safe=True, score=90):
    cut = dict(cold=[], body=[[1, 0, 312], [2, 0, 330]], seconds=642,
               hook="question", close="reaction", suitable=True, title_zh="调查证据", angle="冲突先出现", payoff="证人出现")
    mark = dict(safe=safe, opening_coherent=True, sha="original", fix="修正重复动作",
                rubric=[score], seams=[dict(frame=7800, problem="action", scores=[2, 5, 4],
                                           fact="同一个转身出现两次",fix="按转身对齐接点")])
    return dict(sid=sid, reviews=[mark], feedback=[[cut,mark]])


class Evidence(unittest.TestCase):
    def test_windows_do_not_bridge_dark_gaps(self):
        src = dict(episodes=[dict(ep=1,dur=310,black=[[4,5]]),
                             dict(ep=2,dur=330,black=[[300,301],[300,302]])])
        spans = preflight.windows(src)
        self.assertEqual(spans[0],dict(begin=(1,5),end=(2,300),seconds=605,margin_over_600=5))
        self.assertEqual(spans[1]["seconds"],28)
        self.assertEqual(preflight.windows(dict(episodes=[dict(ep=1,dur=3,black=[[0,3]])])),[])

    def test_new_source_margin_still_requires_full_body(self):
        src = dict(episodes=[dict(ep=1,dur=610,lines=[])])
        cut = rejected()["feedback"][0][0]
        self.assertEqual(director.checked(dict(cut,body=[[1,0,600.04]]),dict(pay=2),src)["seconds"],600.04)
        for body in ([[1,0,600]], [[1,0,599],[1,603,609]], [[2,0,609]]):
            with self.assertRaises(ValueError):
                director.checked(dict(cut,body=body),dict(pay=2),src)

    def test_exact_first_question_does_not_restore_previous_subtitle(self):
        e = dict(ep=5, dur=108.88, lines=[[84.28,87.76,"Christmas",[[84.28,84.72,"Christmas"]]]])
        self.assertEqual(director.trim(e,84.28,0,precise=True)[1],84.28)
        self.assertLess(director.trim(e,84.44,0,precise=True)[1],84.28)
        self.assertLess(director.trim(e,84.28,0)[1],84.28)

    def test_motion_match_and_static_or_unrelated_shots(self):
        seq = [[(i*37+j*13)%255 for j in range(80)] for i in range(55)]
        self.assertEqual(preflight.overlap(seq[:30],seq[16:]),14)
        self.assertEqual(preflight.overlap(seq[:20],seq[26:]),0)
        self.assertEqual(preflight.overlap([seq[0]]*22,[seq[0]]*22),0)

    def test_flashback_and_multilingual_advice(self):
        cut, mark = rejected()["feedback"][0]
        cut["cold"]=[[2,120,126]]
        mark["seams"][0]["frame"]+=150
        risk, = preflight.problems(cut,mark)
        self.assertEqual((risk["out_ep"],risk["in_ep"],risk["out_sec"]),(1,2,312))
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            for sid in ("1","2","3"):
                save(folder/"rejects"/(sid+".json"),rejected(sid))
            plan=[dict(sid=str(i),resource="A" if i!=3 else "B") for i in range(1,5)]
            one, = preflight.shared_hints(folder,plan,plan[-1])
            self.assertEqual(one["versions"],2)
            self.assertNotIn("out_sec",one)
            self.assertEqual(preflight.shared_hints(folder,plan,plan[2]),[])

    @unittest.skipUnless(shutil.which("ffmpeg"),"requires FFmpeg")
    def test_exact_frame_on_real_media(self):
        from PIL import Image
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src=root/"e01.mp4"
            subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",
                            "color=black:s=90x160:r=25:d=3,drawbox=color=white:t=fill:enable='eq(n,33)'",
                            "-c:v","libx264","-threads","1",str(src)], check=True, timeout=20)
            Image.new("RGB",(240,240)).save(src.with_suffix(".jpg"))
            head,tail=preflight._page(src,1,75,33,70,root/"sheet.jpg")
            self.assertGreater(min(head[0]),235)
            self.assertLess(max(head[1]),20)
            self.assertTrue(tail)


class Repair(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)/"days"/"20261228"
        self.m=dict(board_day="2026-12-28",resources={"A":2},listed=["1"],tag="test")
        self.p=[dict(sid=s,resource="A",rec_resource="A",rec_day=self.m["board_day"],
                     lang="en",pay=3) for s in ("1","2")]
        self.cap=dict(x={},fb={})
        self.base=self.d/"rejects/1.json"
        save(self.base,rejected())

    def jobs(self,accepted=(),running=()):
        return production.board_jobs(self.d,self.p,accepted,{},self.cap,self.m,running)

    def test_quota_lease_and_only_one_extra_attempt(self):
        self.assertEqual(self.jobs()[0]["row"]["sid"],"2")
        save(self.d/"unavailable/2.json",{})
        job=production.choose(self.jobs(),set(),2,Counter(),self.cap,0)
        self.assertTrue(job["row"]["repair_only"])
        self.assertEqual(self.jobs(running=[job]),[])
        self.assertEqual(self.jobs()[0]["number"],job["number"])
        accepted=dict(row=job["row"],number=job["number"],state="uncertain")
        self.assertFalse(self.jobs([accepted]))
        save(self.d/"repairs/1.json",dict(reason="still rejected"))
        self.assertFalse(self.jobs())
        self.assertEqual(load(self.base),rejected())

    def test_unrated_unsafe_and_low_score_never_requeued(self):
        save(self.d/"unavailable/2.json",{})
        for data in (rejected(safe=False),rejected(score=84),dict(rejected(),reviews=[]),{}):
            save(self.base,data)
            self.assertEqual(self.jobs(),[])

    def test_repair_rerenders_and_requires_independent_approval(self):
        save(self.d/"unavailable/2.json",{})
        job=self.jobs()[0]
        root=job["root"]
        src=dict(dur=700,episodes=[dict(ep=i,lines=[],dur=350) for i in (1,2)])
        original=rejected()["feedback"][0][0]
        modified=dict(original,body=[[1,0,312],[2,0.6,330]],seconds=641.4)
        with patch.object(owner,"refine",return_value=modified),patch.object(owner,"write_cut") as generate, \
                patch.object(owner,"ENCODE",contextlib.nullcontext()), \
                patch.object(owner,"render",return_value=dict(sha="new")) as render, \
                patch.object(owner,"final_review",return_value=dict(rubric=[94],safe=True)) as review, \
                patch.object(owner,"verdict",return_value=False),patch.object(owner,"request") as request:
            with self.assertRaises(director.Unsuitable):
                owner.make_one(job["row"],src,root,[],self.m,1)
            render.assert_called_once()
            review.assert_called_once()
            generate.assert_not_called()
            request.assert_not_called()
        self.assertFalse(list(self.d.glob("slot-*.json")))

    def test_caption_only_cannot_repeat_failed_timeline(self):
        save(self.d/"unavailable/2.json",{})
        job=self.jobs()[0]
        original=rejected()["feedback"][0][0]
        with patch.object(owner,"refine",return_value=dict(original,hook="different")), \
                patch.object(owner,"render") as render:
            with self.assertRaisesRegex(director.Unsuitable,"unchanged"):
                owner.make_one(job["row"],dict(dur=700),job["root"],[],self.m,1)
            render.assert_not_called()
