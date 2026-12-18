import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from common import COS, save
from cut_report import export
from scoring import LEGACY_VERSION, VERSION


class ScoreColumns(unittest.TestCase):
    def test_mixed_versions_keep_original_column_positions(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            save(d / "meta.json", dict(tag="D", target=50))
            for number, scores in enumerate((
                dict(rubric=[23, 23, 20, 14, 15]),
                dict(scheme=LEGACY_VERSION, rubric=[23, 23, 20, 14, 15]),
                dict(scheme=VERSION, rubric=[19, 18, 19, 14, 10, 13], seams=[{}, {}]),
            ), 1):
                slot = dict(
                    number=number,
                    state="reviewed",
                    row=dict(sid=1, resource=17, lang="en", name="Test", lane="new", published="20261218"),
                    qa=dict(duration=606.36, sha=f"file-{number}"),
                    mark=dict(reason="审核依据", continuity="开场承接证据", **scores),
                    cut=dict(angle="选题内容", payoff="悬念内容"),
                    req=dict(url=COS + "test.mp4", name="test.mp4", remark="备注内容"),
                )
                save(d / f"slot-{number:02d}.json", slot)
            export(d)
            with (d / "report.csv").open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                rows = list(reader)
                self.assertEqual(reader.fieldnames[26], "选题")
                self.assertEqual(reader.fieldnames[37], "入库核验时长来源")
        self.assertEqual([row["评分版本"] for row in rows], ["legacy", LEGACY_VERSION, VERSION])
        self.assertEqual([row["AI复审"] for row in rows], ["95", "95", "93"])
        for row in rows:
            self.assertNotIn(None, row)
            self.assertEqual(row["选题"], "选题内容")
            self.assertEqual(row["衔接检查"], "开场承接证据")
            limits = [row[k] for k in ("开场满分", "叙事满分", "视听满分")]
            seams = [row[k] for k in ("衔接自然度15", "复核切点数")]
            if row["评分版本"] == VERSION:
                self.assertEqual(limits, ["20", "20", "10"])
                self.assertEqual(seams, ["13", "2"])
            else:
                self.assertEqual(limits, ["25", "25", "15"])
                self.assertEqual(seams, ["", ""])
