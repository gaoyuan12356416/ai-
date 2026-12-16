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
