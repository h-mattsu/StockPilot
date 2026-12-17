"""mini-swing-f1: the forward check of the smallest-gap order (docs/analysis/mini-swing/protocol-f1.md)."""

from datetime import date, timedelta
from unittest import TestCase

from stockpilot import mini_swing as ms


def sessions(first, last):
    out, d = [], first
    while d <= last:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def pool(win):
    """Six stocks in hash order; the one nearest its average gains ``win`` per trade, the rest gain nothing."""
    gaps = [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01]
    return [(f"c{i}", g, (100.0, 100.0 * (1 + (win if g == -0.01 else 0.0)), "close"), None)
            for i, g in enumerate(gaps)]


class F1Test(TestCase):
    def setUp(self):
        self.days = sessions(date(2026, 12, 1), date(2027, 12, 10))

    def order(self, last, win=0.02):
        return {d: pool(win) for d in self.days if ms.F1_FIRST <= d <= min(last, ms.F1_LAST)}

    def test_forms_pick_their_own_four(self):
        picks = ms.f1_picks({date(2027, 1, 4): pool(0.02)}, {date(2027, 1, 4)}, 0.0)
        self.assertEqual(len(picks["least"]), 4)
        self.assertAlmostEqual(sum(v for _, v in picks["least"]), 0.02)  # the nearest stock is in the four
        self.assertEqual(sum(v for _, v in picks["page"]), 0.0)  # biggest gaps first: it is left out
        self.assertEqual(sum(v for _, v in picks["hash"]), 0.0)  # hash order: the first four

    def test_no_verdict_before_the_period_ends(self):
        card = ms.score_f1(self.order(date(2027, 6, 30)), [d for d in self.days if d <= date(2027, 7, 5)],
                           lambda d: True)
        self.assertFalse(card["complete"])
        self.assertTrue(card["verdict"].startswith("途中経過"))
        self.assertGreater(card["results"]["0.0"]["least"]["n"], 0)

    def test_verdict_once_every_buy_day_is_in(self):
        card = ms.score_f1(self.order(ms.F1_LAST), self.days, lambda d: True)
        self.assertTrue(card["complete"])
        self.assertEqual(card["verdict"], "離れ方が小さい順の方が良い")
        self.assertEqual(card["results"]["0.0"]["least_minus_hash"]["months"], 12)

    def test_reverse_and_no_difference(self):
        self.assertEqual(ms.score_f1(self.order(ms.F1_LAST, -0.02), self.days, lambda d: True)["verdict"],
                         "順番なしの方が良い")
        self.assertEqual(ms.score_f1(self.order(ms.F1_LAST, 0.0), self.days, lambda d: True)["verdict"],
                         "差を確認できない")

    def test_a_missing_day_blocks_the_verdict(self):
        order = self.order(ms.F1_LAST)
        del order[date(2027, 3, 1)]
        self.assertFalse(ms.score_f1(order, self.days, lambda d: True)["complete"])

    def test_days_without_short_reports_wait(self):
        order = self.order(date(2027, 1, 29))
        held = date(2027, 1, 27)  # the session two before 2027-01-29
        card = ms.score_f1(order, self.days, lambda d: d != held)
        self.assertEqual(card["waiting_for_short_reports"], ["2027-01-29"])
        self.assertEqual(card["buy_days"], len(order) - 1)
