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


class PlanTest(TestCase):
    def test_orders_stop_before_the_close_only_day(self):
        # Day 3 (index 2) falls through the stop, but P1's orders are cancelled: it sells at the close.
        path = [bar(100, 101, 99, 100), bar(100, 101, 99, 100), bar(99, 99, 90, 91)]
        self.assertEqual(ms.simulate_plan(path, 0.03, -0.05, 2, 2), (100, 91, "close"))
        self.assertEqual(ms.simulate_plan(path, 0.03, -0.05, 3, 2), (100, 95, "stop"))
        # Target on day 2, stop on the open gap, a limit-down close sells the next open.
        path = [bar(100, 101, 99, 100), bar(101, 104, 100, 102), bar(100, 100, 100, 100)]
        self.assertEqual(ms.simulate_plan(path, 0.03, -0.05, 2, 2), (100, 103, "target"))
        path = [bar(100, 101, 99, 100), bar(93, 94, 92, 93), bar(100, 100, 100, 100)]
        self.assertEqual(ms.simulate_plan(path, 0.03, -0.05, 2, 2), (100, 93, "stop"))
        path = [bar(100, 100, 90, 90, ll=1), bar(85, 86, 80, 82), bar(80, 80, 80, 80)]
        self.assertEqual(ms.simulate_plan(path, 0.03, -0.05, 2, 2), (100, 85, "stop"))
        self.assertIsNone(ms.simulate_plan([bar(100, 101, 99, 100), None, bar(1, 1, 1, 1)], 0.03, -0.05, 2, 2))
        self.assertEqual(ms.simulate_plan(path, 0.03, -0.05, 0, 2), (100, 80, "close"))

    def test_p4_is_v1(self):
        import random
        rng = random.Random(3)
        for _ in range(500):
            path, price = [], 100.0
            for _ in range(5):
                o = price * (1 + rng.uniform(-0.06, 0.06))
                h, l = o * (1 + rng.uniform(0, 0.05)), o * (1 - rng.uniform(0, 0.05))
                c = rng.uniform(l, h)
                path.append(bar(o, h, l, c, ll=int(rng.random() < 0.05)))
                price = c
            v1 = ms.simulate(100, path, 0, 0.03, -0.05, 3)
            mine = ms.simulate_plan(path, 0.03, -0.05, *ms.PLANS["P4"])
            self.assertEqual(v1, None if mine is None else mine[:2])

    def test_verdicts(self):
        good = [(date(y, m, 1), 100, 101, "close") for y in (2018, 2023, 2024, 2025) for m in range(1, 13)]
        bad = [(date(y, m, 1), 100, 99, "stop") for y in (2018, 2023) for m in range(1, 13)]
        trades = {p: bad for p in ms.PLANS}
        trades["P1"] = good
        verdicts, table = ms.score_plans(trades)
        self.assertEqual(verdicts["P1"], "使える")
        self.assertEqual(verdicts["deadline"], "3日目のまま")
        self.assertEqual(table["P1"]["B"]["exits_pct"]["close"], 100.0)
        trades["P3"] = trades["P2"] = good + good
        verdicts, _ = ms.score_plans(trades)
        self.assertEqual(verdicts["deadline"], "3日目のまま")  # equal means are not above
