from datetime import date
from unittest import TestCase

from stockpilot import mini_swing as ms


def bar(o, h, l, c, ll=0):
    return [o, h, l, c, 1, 1e9, c, 0, ll]


class SimulateTest(TestCase):
    def test_day_trade_at_the_open(self):
        self.assertEqual(ms.simulate(100, [bar(100, 103, 99, 101)], 0, None, None, 0), (100, 101))
        self.assertEqual(ms.simulate(100, [bar(100, 103, 99, 101)], 0, 0.02, None, 0), (100, 102))
        # Both the stop and the target were reached: the stop counts first.
        self.assertEqual(ms.simulate(100, [bar(100, 103, 97, 101)], 0, 0.02, -0.02, 0), (100, 98))

    def test_limit_buy(self):
        self.assertIsNone(ms.simulate(100, [bar(100, 101, 99, 100)], 0.01, None, None, 0))  # touched, not below
        self.assertEqual(ms.simulate(100, [bar(100, 101, 98, 100)], 0.01, None, None, 0), (99, 100))
        self.assertEqual(ms.simulate(100, [bar(95, 101, 94, 100)], 0.01, None, None, 0), (95, 100))  # opened lower
        # On the fill day the target counts only when the close is above it.
        self.assertEqual(ms.simulate(100, [bar(100, 104, 98, 100)], 0.01, 0.02, None, 0), (99, 100))
        self.assertEqual(ms.simulate(100, [bar(100, 104, 98, 102)], 0.01, 0.02, None, 0)[1], 99 * 1.02)

    def test_later_days(self):
        path = [bar(100, 100, 99.5, 100), bar(96, 97, 95, 96), bar(100, 100, 100, 100)]
        self.assertEqual(ms.simulate(100, path, 0, 0.05, -0.03, 1), (100, 96))  # gap below the stop: the open
        path = [bar(100, 100, 99.5, 100), bar(106, 107, 105, 106)]
        self.assertEqual(ms.simulate(100, path, 0, 0.05, -0.03, 1), (100, 106))  # gap above the target
        path = [bar(100, 100, 99.5, 100), bar(100, 101, 99, 100.5)]
        self.assertEqual(ms.simulate(100, path, 0, 0.05, -0.03, 1), (100, 100.5))  # the deadline's close
        self.assertIsNone(ms.simulate(100, [bar(100, 100, 99.5, 100), None], 0, None, None, 1))

    def test_limit_down_close_sells_the_next_open(self):
        path = [bar(100, 100, 90, 90, ll=1), bar(85, 86, 80, 82)]
        self.assertEqual(ms.simulate(100, path, 0, None, -0.03, 0), (100, 85))

    def test_summary_and_choice(self):
        rows = [(date(2018, m, 1), 100, 101) for m in range(1, 13)] + [(date(2023, m, 1), 100, 99) for m in range(1, 13)]
        out = ms.summarize(rows, 0.0005)
        self.assertEqual((out["n"], out["years"], out["years_positive"]), (24, 2, 1))
        trades = {c: rows for c in ms.grid()}
        chosen, table = ms.score(trades)
        self.assertEqual(len(table), 180)
        self.assertEqual(chosen["day_trade"]["verdict"], "差を確認できない（採用しない）")
        self.assertLess(chosen["mini_swing"]["B"]["mean_pct"], 0)
