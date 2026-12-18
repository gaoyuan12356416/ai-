import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from director import checked, verdict, final_review
from scoring import VERSION, totals
from seam_review import summary, validate


def decision(frame, scores=None):
    return dict(frame=frame, scores=scores or [5, 5, 5], problem="none", fix="",
                fact="切点%d处放下信纸再转头" % frame)


class Review(unittest.TestCase):
    def setUp(self):
        self.qa = dict(sha=hashlib.sha256(b"movie").hexdigest(), duration=633.28, frames=15832,
                       delta=0, lufs=-15, peak=-2, observations=[],
                       spec=dict(file="movie.mp4", structure="linear"),
                       edl=[["ep1", 0, 7500, None], ["ep2", 0, 8250, None]])
        self.rows = [decision(7500), decision(15750)]
        self.overall = dict(checks=[[5] * n for n in (4, 4, 4, 3, 2)],
                            evidence=[dict(t=t, fact=f"实际画面中的人物{i}") for i,t in enumerate((2, 310, 630, 3, 80))],
                            editor_run={"model": "test"}, safe=True, opening_coherent=True,
                            opening="人物看信", ending="人物回应", continuity="接到信件", reason="通过测试", fix="")
        self.overall["pass"] = True

    def grade(self):
        scores, ev = summary(self.rows)
        mark = dict(self.overall, scheme=VERSION, sha=self.qa["sha"], seams=self.rows,
                    checks=self.overall["checks"] + [scores], evidence=self.overall["evidence"] + [ev])
        mark["rubric"] = totals(mark, self.qa["duration"])
        return mark

    def test_hard_defect_overrides_full_marks(self):
        self.assertTrue(verdict(self.qa, self.grade()))
        for problem in ("action", "flash", "fragment", "story", "audio", "uncertain"):
            self.rows[0].update(problem=problem, fix="前移入点")
            self.assertFalse(verdict(self.qa, self.grade()))

    def test_missing_duplicate_off_by_one_and_reordered(self):
        valid = self.grade()
        for bad in (self.rows[:1], self.rows[::-1], [self.rows[0]] * 2,
                    [decision(7499), self.rows[1]], [decision(7500.0), self.rows[1]]):
            with self.assertRaises(ValueError):
                verdict(self.qa, dict(valid, seams=bad))
        for bad in (dict(scores=[5, 5, True]), dict(problem=""), dict(fact="")):
            with self.assertRaises(ValueError):
                validate([{**self.rows[0], **bad}], [7500])

    def test_combines_worst_by_dimension(self):
        self.rows[0]["scores"] = [3, 5, 5]
        self.rows[1]["scores"] = [5, 4, 4]
        mark = self.grade()
        self.assertEqual(mark["checks"][-1], [3, 4, 4])
        self.assertFalse(verdict(self.qa, mark))
        mark["checks"][-1] = [5, 5, 5]
        mark["rubric"][-1] = 15
        with self.assertRaises(ValueError):
            verdict(self.qa, mark)

    def test_merged_sample_edges_and_dialogue(self):
        from audit import audio_filter, audio_windows
        from seam_review import local_asr
        windows = audio_windows(640, [31.8, 32.4, 301, 624.1])
        self.assertEqual([[round(s, 2) for s in pair] for pair in windows],
                         [[0, 33.7], [299.8, 302.3], [622.9, 640]])
        self.assertEqual(audio_filter(windows),
                         "aselect='between(t,0.00,33.70)+between(t,299.80,302.30)+between(t,622.90,640.00)',asetpts=N/SR/TB")
        self.assertEqual(local_asr(301, windows, [[1, 2, "early"], [34, 36, "middle"]]), ["middle"])
        speech = [[31, 35, "wrong window", [[31, 31.3, "wrong"], [34, 34.3, " window"]]]]
        self.assertEqual(local_asr(301, windows, speech), ["window"])

    def test_full_flow_returns_feedback_and_checks_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "movie.mp4").write_bytes(b"movie")
            cut = dict(suitable=True, hook="Hello", close="Where?", body=[[1, 0, 300], [2, 0, 330]],
                       cold=[], transition="none", structure="linear")
            source = dict(episodes=[dict(lines=[], dur=300), dict(lines=[], dur=330)])
            row = dict(name="Test", lang="en")
            windows = [dict(frame=r["frame"], sheet=str(i)) for i,r in enumerate(self.rows)]
            self.rows[0].update(problem="action", fix="补回手部动作")
            with patch("sample.transcribe", return_value={"lines":[]}), patch("seam_review.build", return_value=windows), \
                patch("director.infer", side_effect=[dict(seams=self.rows,editor_run={"model":"test"}), self.overall]) as infer:
                mark = final_review(row, source, cut, self.qa, root)
                self.assertEqual([c.args[-1] for c in infer.call_args_list], ["seams", "review"])
                self.assertIn("补回手部动作", mark["fix"])
                self.assertFalse(mark["pass"])
                self.assertFalse(verdict(self.qa, mark))
                (root / "movie.mp4").write_bytes(b"other")
                with self.assertRaisesRegex(ValueError, "movie changed"):
                    final_review(row, source, cut, self.qa, root)

    def test_reject_story_jumps_for_both_openers(self):
        source = dict(episodes=[dict(ep=i, dur=350, lines=[]) for i in (1, 2, 3)])
        for cold in ([], [[2, 12, 25]]):
            for body in ([[1, 0, 190], [1, 245, 350], [2, 0, 350]], [[1, 0, 350], [3, 0, 350]]):
                with self.assertRaisesRegex(ValueError, "continuous body"):
                    checked(dict(cold=cold,body=body,suitable=True),dict(pay=4),source)
