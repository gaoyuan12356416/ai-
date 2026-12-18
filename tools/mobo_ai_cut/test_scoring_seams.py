"""A bad join must not disappear into strong picture and sound scores."""

import unittest

from scoring import LEGACY_VERSION, VERSION, meets_standard, totals, weak_points


def review(scheme=VERSION):
    widths = (4, 4, 4, 3, 2, 3) if scheme == VERSION else (5, 5, 4, 3, 3)
    times = (2, 260, 601, 3, 551, 41.28)
    return dict(
        scheme=scheme,
        checks=[[5] * n for n in widths],
        evidence=[dict(t=t, fact=f"第{i}组可核验证据") for i, t in enumerate(times[:len(widths)])],
    )


def passes(mark):
    mark["rubric"] = totals(mark, 606.36)
    return meets_standard(mark, 606.36)


class SeamScoring(unittest.TestCase):
    def test_independent_minimum_and_criterion_floor(self):
        mark = review()
        self.assertTrue(passes(mark))
        self.assertEqual(mark["rubric"], [20, 20, 20, 15, 10, 15])
        for scores, accepted in (([4, 4, 4], True), ([3, 4, 4], False), ([5, 2, 5], False)):
            with self.subTest(scores=scores):
                mark["checks"][-1] = scores
                self.assertEqual(passes(mark), accepted)
                self.assertGreater(sum(mark["rubric"]), 90)
        mark["checks"][-1] = [5, 5, 5]
        mark["checks"][4] = [3, 4]
        self.assertFalse(passes(mark))

    def test_no_missing_or_unbound_grade(self):
        mark = review()
        self.assertTrue(passes(mark))
        mark["checks"][-1][1] -= 1
        with self.assertRaises(ValueError):
            meets_standard(mark, 606.36)
        for key in ("checks", "evidence"):
            mark = review()
            mark[key].pop()
            with self.assertRaises(ValueError):
                passes(mark)
        mark = review()
        mark["evidence"][-1]["t"] = 607
        with self.assertRaises(ValueError):
            passes(mark)

    def test_preserve_recorded_v1_and_refuse_mixed_schemes(self):
        original = review(LEGACY_VERSION)
        original["checks"] = [[4, 5, 5, 4, 5], [5, 5, 4, 4, 5], [5] * 4, [5, 4, 5], [5] * 3]
        original["rubric"] = [23, 23, 20, 14, 15]
        self.assertTrue(meets_standard(original, 606.36))
        self.assertEqual(sum(original["rubric"]), 95)
        for wrong in (VERSION, "unknown", None):
            with self.assertRaises(ValueError):
                passes({**original, "scheme": wrong})
        with self.assertRaises(ValueError):
            passes({**review(), "scheme": LEGACY_VERSION})

    def test_five_critical_checks_still_apply_to_both_versions(self):
        for scheme in (VERSION, LEGACY_VERSION):
            for i, j in ((0, 1), (0, -1), (1, 1), (2, 1), (2, 3)):
                with self.subTest(scheme=scheme, i=i, j=j):
                    mark = review(scheme)
                    mark["checks"][i][j] = 3
                    self.assertEqual(len(weak_points(mark)), 1)
                    self.assertFalse(passes(mark))


if __name__ == "__main__":
    unittest.main()
