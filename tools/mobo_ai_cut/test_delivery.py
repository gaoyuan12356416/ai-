import unittest
from unittest.mock import patch

from delivery import coverage, fb_posts, validate_x


class Coverage(unittest.TestCase):
    def test_confirmed_only(self):
        task = dict(q=4, l=8, p="44", m=9000, s="published", u=0)
        ledger = [dict(q=4, l=8, p="44", m="9000")]
        self.assertEqual(validate_x([task], ledger), {("9000", "44")})
        for change in [dict(q=5), dict(p=""), dict(m="333"), dict(l=2), dict(s="failed"), dict(u=1)]:
            self.assertFalse(validate_x([{**task, **change}], ledger))

    def test_page_receipt(self):
        t = dict(id=45, p="12_34", post="12_34", s="published", proof="published", u=0, unresolved=0, m=80)
        with patch(
            "delivery.rows",
            return_value=[
                t,
                dict(t, id=46, m=81, unresolved=1),
                dict(t, id=47, m=82, post="no"),
                dict(t, id=48, m=83, s="ready"),
            ],
        ):
            self.assertEqual(fb_posts(["80", "81", "82", "83"]), ({("80", "12_34")}, 1))

    def test_no_inflation(self):
        with (
            patch("delivery.x_posts", return_value=({("1", "11"), ("2", "22")}, 0)),
            patch("delivery.fb_posts", return_value=({("2", "25"), ("2", "26"), ("3", "55")}, 1)),
        ):
            result = coverage({"1", "2", "3", "4"})
        self.assertEqual(result["any_platform"], 3)
        self.assertEqual(result["both_platforms"], 1)
        self.assertEqual(result["unconfirmed"], ["4"])
        self.assertEqual(result["fb"], dict(unknown=1, posts=3, materials=2))

    def test_outage_is_not_zero(self):
        with (
            patch("delivery.x_posts", side_effect=OSError),
            patch("delivery.fb_posts", return_value=(set(), 0)),
        ):
            result = coverage({"4"})
        self.assertNotIn("any_platform", result)
        self.assertEqual(result["x"]["unavailable"], "OSError")


class ReviewCounts(unittest.TestCase):
    def test_recheck_legacy_and_seam_reviews_with_their_own_criteria(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from common import save
        from delivery import review_counts
        from scoring import LEGACY_VERSION, VERSION

        # A 3 on the opening bridge in v1, and only 11/15 on joins in v2.
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            for version, checks in (
                (LEGACY_VERSION, [[5, 5, 5, 5, 3], [5] * 5, [5] * 4, [5] * 3, [5] * 3]),
                (VERSION, [[5] * 4, [5] * 4, [5] * 4, [5] * 3, [5] * 2, [3, 4, 4]]),
            ):
                folder = d / "scratch" / version / "v1"
                facts = [dict(t=t, fact=f"成片证据时间点{t}") for t in (3, 118, 600, 4, 135, 235)]
                mark = dict(sha=version, scheme=version, safe=True, opening_coherent=True, quality_ok=True,
                            checks=checks, rubric=list(map(sum, checks)), evidence=facts[:len(checks)])
                mark["pass"] = True
                save(folder / "score.json", mark)
                save(folder / "qa01/record.json", dict(duration=620))
            result = review_counts(d, [])
            self.assertEqual(set(result), {LEGACY_VERSION, VERSION})
            for version in result:
                self.assertEqual(result[version]["high_score_veto"], 1)

    def test_editorial_veto_after_scratch_cleanup(self):
        from common import save
        from delivery import review_counts
        from scoring import VERSION
        from pathlib import Path
        from tempfile import TemporaryDirectory

        bad = dict(sha="c", rubric=[20, 19, 17, 15, 10, 11], safe=True, scheme=VERSION,
                   opening_coherent=True, quality_ok=False)
        bad["pass"] = True
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            save(d / "rejects/3.json", dict(reviews=[bad]))
            self.assertEqual(review_counts(d, [], True)[VERSION]["high_score_veto"], 1)

    def test_approved_plus_revisions_are_counted_once(self):
        import tempfile
        from pathlib import Path
        from common import save
        from delivery import review_counts

        bad = dict(sha="a", rubric=[24, 24, 18, 14, 13], safe=True, opening_coherent=False)
        good = dict(sha="b", rubric=[24, 24, 19, 14, 14], safe=True, opening_coherent=True)
        good["pass"] = True
        seq = [dict(row=dict(sid="1"), qa=dict(sha="b"), mark=good, previous_reviews=[bad])]
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            save(d / "scratch" / "0001-1" / "v1" / "score.json", bad)
            save(d / "rejects" / "2.json", dict(reviews=[dict(bad, sha="c", rubric=[20, 20, 16, 12, 11])]))
            result = review_counts(d, seq, True)["legacy"]
            self.assertTrue((d/"review-index.json").exists())
            self.assertEqual(review_counts(d,seq)["legacy"],result)
            self.assertEqual(
                result,
                dict(unique_files=3, story_ids=2, high_score_veto=1, max_score=95, below_90=1, approved=1),
            )
