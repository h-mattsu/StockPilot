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
