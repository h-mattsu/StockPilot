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


def wick_bar(o, h, l, c, turnover=1e9):
    return [o, h, l, c, 1, turnover, c, 0, 0]


class WickTest(TestCase):
    def history(self, *days):
        flat = [wick_bar(100, 101, 99.5, 100)] * (ms.AVERAGE_DAYS - len(days))
        return flat + list(days)

    def test_support_is_the_nearest_wick_below_the_close(self):
        far = wick_bar(100, 101, 92, 100)  # wick 8 > body 0, 8% below
        near = wick_bar(100, 101, 96, 99)  # wick 3 > body 1
        self.assertEqual(ms.support(self.history(far, near, wick_bar(100, 101, 99.8, 100)), 10, False), 96)
        # A long body is not a wick day; a wick too close to the close is ignored.
        self.assertIsNone(ms.support(self.history(wick_bar(104, 105, 96, 98), wick_bar(100, 101, 99.6, 100)), 10, False))
        # Outside the last 10 days only the 20-day window sees it.
        old = self.history(near, *[wick_bar(100, 101, 99.5, 100)] * 10)
        self.assertIsNone(ms.support(old, 10, False))
        self.assertEqual(ms.support(old, 20, False), 96)

    def test_volume_condition(self):
        quiet = wick_bar(100, 101, 96, 99, turnover=1e9)
        loud = wick_bar(100, 101, 95, 99, turnover=5e9)
        h = self.history(loud, quiet)
        self.assertEqual(ms.support(h, 10, False), 96)
        self.assertEqual(ms.support(h, 10, True), 95)

    def test_limit_orders(self):
        path = [wick_bar(99, 100, 95.5, 97), wick_bar(97, 99, 96, 98), wick_bar(98, 99, 97, 98.5), wick_bar(98, 98, 98, 98)]
        # Limit 96 × 1.005 = 96.48 fills; day trade sells the close.
        buy, sell, why = ms.wick_trade(path, 100, 96, 0.005, "day")
        self.assertAlmostEqual(buy, 96.48)
        self.assertEqual((sell, why), (97, "close"))
        # The mini swing sells day 3's close when nothing is hit.
        self.assertEqual(ms.wick_trade(path, 100, 96, 0.005, "swing")[1:], (98.5, "close"))
        # The wick stop at 96 × 0.99 = 95.04 is not hit; one at 96.5 × 0.99 is hit on the fill day.
        self.assertEqual(ms.wick_trade(path, 100, 96, 0.005, "swing_wick")[2], "close")
        self.assertEqual(ms.wick_trade(path, 100, 96.5, 0.0, "swing_wick")[2], "stop")
        # Not reached, or the limit too close to the close: no trade.
        self.assertIsNone(ms.wick_trade(path, 100, 94, 0.0, "day"))
        self.assertIsNone(ms.wick_trade(path, 100, 99.2, 0.005, "day"))  # 99.696 ≥ 99.5

    def test_gap_below_the_wick_stop_sells_at_the_purchase(self):
        path = [wick_bar(90, 91, 89, 90.5), wick_bar(90, 90, 90, 90), wick_bar(90, 90, 90, 90)]
        self.assertEqual(ms.wick_trade(path, 100, 96, 0.0, "swing_wick"), (90, 90, "stop"))

    def test_control_keeps_the_depth(self):
        path = [wick_bar(200, 201, 191, 195), wick_bar(195, 196, 194, 195), wick_bar(195, 196, 194, 195)]
        # Wick limit 96 on a 100 close is 4% deep: the control buys a 200 close at 192.
        buy, _, _ = ms.wick_trade(path, 100, 96, 0.0, "day", base=200)
        self.assertAlmostEqual(buy, 192)

    def test_plan_at_the_open_matches_v11(self):
        path = [bar(100, 104, 99, 101), bar(101, 102, 94, 95), bar(95, 96, 94, 95)]
        self.assertEqual(ms.simulate_order(path, None, 2, 2)[:2], ms.simulate_plan(path, 0.03, -0.05, 2, 2)[:2])

    def test_short_flags(self):
        codes = [str(i) for i in range(10)]
        reported = {"0": 0.5, "1": 1.0, "2": 2.0}
        top, anyone = ms.short_flags(codes, reported)
        self.assertEqual(top, {"1", "2"})
        self.assertEqual(anyone, {"0", "1", "2"})
        self.assertEqual(ms.short_flags(codes, {"0": 0.5}), ({"0"}, {"0"}))
        self.assertEqual(ms.short_flags(codes, {}), (set(), set()))


def summary_row(disc, per_type, start, end, fy_start, fy_end, time="15:00:00"):
    return dict(DiscDate=disc, DiscTime=time, Code="10000", DiscNo=disc.replace("-", "") + per_type,
                DocType=f"{'FY' if per_type == 'FY' else per_type}FinancialStatements_Consolidated_JP",
                CurPerType=per_type, CurPerSt=start, CurPerEn=end, CurFYSt=fy_start, CurFYEn=fy_end)


class EarningsFlagsTest(TestCase):
    def reports(self, *rows):
        from stockpilot.jquants import JQuantsMarketData

        return [JQuantsMarketData.parse_summary(r) for r in rows]

    def setUp(self):
        # A March year-end company: 2Q of FY2024 out on 2024-11-08, 3Q on 2025-02-07; the next 2Q is due ~2025-11-08.
        self.rows = self.reports(
            summary_row("2024-11-08", "2Q", "2024-04-01", "2024-09-30", "2024-04-01", "2025-03-31"),
            summary_row("2025-08-08", "1Q", "2025-04-01", "2025-06-30", "2025-04-01", "2026-03-31"),
            summary_row("2025-11-10", "2Q", "2025-04-01", "2025-09-30", "2025-04-01", "2026-03-31"))

    def test_estimate_inside_the_holding(self):
        # Decided Thu 2025-11-06, held Fri 11-07 to Tue 11-11: the estimate (Sat 11-08 -> Fri 11-07) falls inside.
        main, scheduled, actual, when = ms.earnings_flags(self.rows, date(2025, 11, 6), date(2025, 11, 7),
                                                         date(2025, 11, 11))
        self.assertEqual((main, scheduled, actual, when), (True, True, True, date(2025, 11, 7)))

    def test_overdue_estimate_still_leaves_out(self):
        main, scheduled, actual, when = ms.earnings_flags(self.rows, date(2025, 11, 7), date(2025, 11, 10),
                                                         date(2025, 11, 12))
        self.assertEqual((main, scheduled, actual), (True, False, True))  # due 11-07, not out by the cut
        # Once the 2Q is out, the next estimate is the 3Q's (a year after nothing: period end + 45 days).
        main, _, actual, when = ms.earnings_flags(self.rows, date(2025, 11, 11), date(2025, 11, 12),
                                                  date(2025, 11, 14))
        self.assertEqual((main, actual), (False, False))
        self.assertGreater(when, date(2025, 12, 1))

    def test_report_after_the_cut_is_not_known(self):
        rows = self.rows[:2] + self.reports(
            summary_row("2025-11-06", "2Q", "2025-04-01", "2025-09-30", "2025-04-01", "2026-03-31", time="17:30:00"))
        main, _, actual, _ = ms.earnings_flags(rows, date(2025, 11, 6), date(2025, 11, 7), date(2025, 11, 11))
        self.assertTrue(main)  # the 17:30 statement is unknown at the decision: still due
        self.assertTrue(actual)

    def test_no_reports(self):
        self.assertEqual(ms.earnings_flags([], date(2025, 11, 6), date(2025, 11, 7), date(2025, 11, 11)),
                         (False, False, False, None))


class WeekdaysTest(TestCase):
    def test_same_day_is_zero(self):
        from stockpilot.valuation import weekdays_between

        self.assertEqual(weekdays_between(date(2025, 11, 7), date(2025, 11, 7)), 0)
        self.assertEqual(weekdays_between(date(2025, 11, 7), date(2025, 11, 10)), 1)
        self.assertEqual(weekdays_between(date(2025, 11, 10), date(2025, 11, 7)), -1)


class SectorRanksTest(TestCase):
    def test_equal_weight_order_and_exclusions(self):
        def b(c):
            return [c, c, c, c, 1, 1e9, c, 0, 0]

        codes = {f"{1000 + i}0": ("A" if i < 5 else "B" if i < 10 else "C" if i < 14 else "9999") for i in range(16)}
        now = {c: b(110.0 if s == "A" else 90.0 if s == "B" else 200.0) for c, s in codes.items()}
        before = {c: b(100.0) for c in codes}
        common = set(codes) - {"10000"}  # one A stock is not a common stock: A keeps 4, below the minimum
        self.assertEqual(ms.sector_ranks(now, before, codes, common), ["B"])
        self.assertEqual(ms.sector_ranks(now, before, codes, set(codes)), ["A", "B"])  # C has 4, 9999 never
