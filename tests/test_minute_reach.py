from datetime import date
from unittest import TestCase

from stockpilot import minute_reach as mr, minute_swing as mw, watch_page as page


def made(day, high, moves=0.02):
    bars = [("09:00", 1010, 1010, 999, 1000, 1.0), ("10:00", 1000, high, 1000, 1000, 1.0), ("15:30", 1000, 1000, 1000, 1000, 1.0)]
    return dict(day=day, code="1", bars=bars, filled=mw.fill(bars, 1000), buy=1000, moves=moves)


class ReachTest(TestCase):
    def test_price_scales_with_the_range_and_stays_above_the_purchase(self):
        self.assertEqual(page.reach_price(1000, 0.02, 0.5), 1010)
        self.assertEqual(page.reach_price(1000, 0.01, 0.5), 1005)
        self.assertEqual(page.reach_price(300, 0.01, 0.1), 301)
        self.assertEqual(page.reach_price(4000, 0.01, 0.01), 4005)

    def test_best_rise_ends_at_the_stop_and_skips_the_fill_minute(self):
        row = made(date(2025, 1, 6), 1015)
        self.assertAlmostEqual(mr.best_rise(row["bars"], row["filled"]), 0.015)
        bars = [row["bars"][0], ("09:30", 990, 990, 960, 970, 1.0), row["bars"][1]]
        self.assertEqual(mr.best_rise(bars, row["filled"]), 0)

    def test_steady_shares_pass_and_a_changed_second_period_fails(self):
        steady = [made(date(y, 1 + i % 11, 6), 1001 + i % 40) for y in (2025, 2026) for i in range(440)]
        self.assertEqual(mr.check(steady)["verdict"], "合格")
        changed = [made(date(y, 1 + i % 11, 6), 1001 + (i % 40) // (1 if y == 2025 else 4)) for y in (2025, 2026) for i in range(440)]
        self.assertEqual(mr.check(changed)["verdict"], "不合格")


class HeldTest(TestCase):
    def test_days_after_the_purchase(self):
        row = dict(bars=[("09:00", 1000.0, 1000.0, 995.0, 998.0, 1), ("15:30", 998.0, 1004.0, 996.0, 1000.0, 1)], filled=(0, 1000.0, True))
        later = [(1001.0, 1012.0, 990.0, 1005.0), (960.0, 1030.0, 950.0, 1020.0)]
        best, stopped, gain = mr.held(row, later, 1, 1010)
        self.assertEqual((round(best, 4), stopped, round(gain, 4)), (0.004, False, 0.0))
        best, stopped, gain = mr.held(row, later, 2, 1010)
        self.assertEqual((round(best, 4), stopped, round(gain, 4)), (0.012, False, 0.01))
        # Not sold before: an open under the stop sells at that open, and the same day's high no longer counts.
        best, stopped, gain = mr.held(row, later, 3, 1020)
        self.assertEqual((round(best, 4), stopped, round(gain, 4)), (0.012, True, -0.04))
        # A day touching both the sell limit and the stop counts as the stop.
        best, stopped, gain = mr.held(row, [(1000.0, 1015.0, 969.0, 1000.0)], 2, 1010)
        self.assertEqual((stopped, round(gain, 4)), (True, -0.03))
