import random
import unittest

from stockpilot import swing
from stockpilot.swing import Series, net, rsi, simulate, signal


def series(bars, start=0, code="10000"):
    """bars: (o, h, l, c[, v[, ul, ll]]) with a turnover of 1e9 yen and consecutive sessions."""
    sr = Series(code)
    for n, bar in enumerate(bars):
        o, h, l, c, v, ul, ll = (*bar, 1000, 0, 0)[:7] if len(bar) == 4 else (
            (*bar, 0, 0) if len(bar) == 5 else bar)
        sr.append(start + n, (o, h, l, c, v, 1e9, c, ul, ll))
    return sr.compute()


def flat(n, price=100.0, span=2.0):
    return [(price, price + span / 2, price - span / 2, price)] * n


class IndicatorTest(unittest.TestCase):
    def test_rsi_uses_wilder_smoothing(self):
        out = rsi([10, 11, 10, 12], 2)
        self.assertEqual(out[2], 50.0)  # gains 1, losses 1
        # gain = (0.5*1 + 2)/2 = 1.25, loss = (0.5*1 + 0)/2 = 0.25
        self.assertAlmostEqual(out[3], 100 - 100 / (1 + 1.25 / 0.25))

    def test_bars_without_prices_are_skipped(self):
        sr = Series("1")
        sr.append(0, (None, None, None, None, 0, 0, None, 0, 0))
        sr.append(1, (10, 11, 9, 10, 5, 50, 10, 0, 0))
        self.assertEqual(list(sr.s), [1])

    def test_atr_and_prior_windows(self):
        sr = series(flat(30))
        self.assertAlmostEqual(sr.atr20[25], 2.0)
        self.assertAlmostEqual(sr.high20[25], 101.0)
        self.assertAlmostEqual(sr.low10[25], 99.0)
        self.assertTrue(swing.isnan(sr.high20[19]))


class SignalTest(unittest.TestCase):
    def test_breakout_needs_trend_volume_and_strong_close(self):
        bars = [(100 + n * 0.1, 101 + n * 0.1, 99 + n * 0.1, 100 + n * 0.1) for n in range(220)]
        bars.append((122, 126, 121.5, 125.5, 2000))
        sr = series(bars)
        self.assertTrue(signal("A", sr, 220))
        weak = series(bars[:-1] + [(122, 126, 121.5, 125.5, 1200)])
        self.assertFalse(signal("A", weak, 220))

    def test_pullback_needs_uptrend_and_oversold_rsi(self):
        bars = [(100 + n * 0.2, 101 + n * 0.2, 99 + n * 0.2, 100 + n * 0.2) for n in range(220)]
        bars += [(143, 144, 140, 141), (141, 141.5, 137, 138)]
        sr = series(bars)
        self.assertLess(sr.rsi2[221], 10)
        self.assertTrue(signal("B", sr, 221))

    def test_gap_up_must_hold(self):
        bars = flat(25) + [(105, 110, 104.5, 109, 4000)]
        self.assertTrue(signal("C", series(bars), 25))
        faded = flat(25) + [(105, 106, 100, 101, 4000)]
        self.assertFalse(signal("C", series(faded), 25))


class SimulateTest(unittest.TestCase):
    def setUp(self):
        self.base = flat(25)  # ATR20 = 2, low10 = 99

    def trade(self, after, setup="A", last=1000):
        sr = series(self.base + after)
        return simulate(setup, sr, 24, last)

    def test_gap_through_stop_fills_at_open(self):
        trade, _ = self.trade([(100, 101, 99.5, 100.5), (95, 96, 94, 95)])
        self.assertEqual((trade["exit"], trade["exit_kind"], trade["held"]), (95, "stop", 2))
        self.assertEqual(trade["stop"], 96)

    def test_intraday_stop_fills_at_stop(self):
        trade, _ = self.trade([(100, 101, 99.5, 100.5), (100, 100.5, 95.5, 99.8)])
        self.assertEqual((trade["exit"], trade["exit_reason"]), (96, "損切り"))

    def test_entry_day_low_triggers_stop(self):
        trade, _ = self.trade([(100, 101, 95, 99)])
        self.assertEqual((trade["exit"], trade["exit_reason"], trade["held"]), (96, "損切り（仕掛け日）", 1))

    def test_close_exit_sells_next_open(self):
        trade, _ = self.trade([(100, 101, 99.5, 100.5), (100, 100.2, 98.5, 98.8), (98, 99, 97.5, 98.5)])
        self.assertEqual((trade["exit"], trade["exit_reason"], trade["held"]), (98, "引け基準", 3))

    def test_limit_down_lock_defers_the_sale(self):
        trade, _ = self.trade([(100, 101, 99.5, 100.5), (100, 100.2, 98.5, 98.8),
                               (97, 97, 97, 97, 10, 0, 1), (96.5, 97, 96.2, 96.8)])
        self.assertEqual((trade["exit"], trade["held"]), (96.5, 4))

    def test_time_stop(self):
        trade, _ = self.trade([(100, 101, 99.5, 100.5)] * 12, setup="B")
        self.assertEqual((trade["exit_reason"], trade["held"]), ("引け基準", 2))
        sr = series([(100 + n * 0.1, 101 + n * 0.1, 99 + n * 0.1, 100 + n * 0.1) for n in range(40)])
        trade, _ = simulate("A", sr, 24, 1000)
        self.assertEqual(trade["exit_reason"], "日足の途絶")
        sr = series(self.base + [(100, 101, 99.5, 100.5)] * 45)
        trade, _ = simulate("A", sr, 24, 1000)
        self.assertEqual((trade["exit_reason"], trade["held"]), ("保有上限", 41))

    def test_no_fill_on_limit_up_open_or_missing_next_session(self):
        _, reason = self.trade([(110, 110, 110, 110, 10, 1, 0)])
        self.assertEqual(reason, "ストップ高で約定せず")
        sr = series(self.base)
        sr.append(30, (100, 101, 99, 100, 10, 1e9, 100, 0, 0))
        self.assertEqual(simulate("A", sr, 24, 1000)[1], "翌営業日の日足なし")

    def test_gap_stop_at_entry_or_above_is_skipped(self):
        bars = flat(24) + [(105, 110, 104.5, 109, 4000), (104, 105, 103, 104)]
        sr = series(bars)
        self.assertEqual(simulate("C", sr, 24, 1000)[1], "損切り値が仕掛け値以上")

    def test_open_at_data_end(self):
        trade, _ = self.trade([(100, 101, 99.5, 100.5)], last=25)
        self.assertEqual((trade["exit"], trade["exit_reason"]), (100.5, "未決済"))

    def test_costs_and_r_multiple(self):
        trade = dict(entry=100.0, stop=96.0, exit=104.0, exit_kind="open")
        ret, r = net(trade)
        self.assertAlmostEqual(ret, 104 * 0.9985 / (100 * 1.0015) - 1)
        self.assertAlmostEqual(r, (104 * 0.9985 - 100 * 1.0015) / 4)
        stop = dict(trade, exit_kind="stop", exit=96.0)
        self.assertAlmostEqual(net(stop, 2)[0], 96 * (1 - 0.005) / (100 * 1.003) - 1)


class RunTest(unittest.TestCase):
    def test_replay_writes_results_and_trades(self):
        import json
        import tempfile
        from datetime import date, timedelta
        from pathlib import Path

        rng = random.Random(7)
        days = [date(2022, 1, 3) + timedelta(days=n) for n in range(320)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bars").mkdir()
            (root / "master").mkdir()
            (root / "sessions.json").write_text(json.dumps([str(d) for d in days]))
            prices = {f"{n}0000": 500.0 for n in range(1, 9)}
            for d in days:
                rows = {}
                for code in prices:
                    o = prices[code] * (1.05 if rng.random() < 0.03 else 1 + rng.gauss(0.001, 0.01))
                    c = o * (1 + rng.gauss(0.002, 0.015))
                    rows[code] = [o, max(o, c) * 1.01, min(o, c) * 0.99, c,
                                  1e6 * (4 if rng.random() < 0.05 else 1), 1e9, c, 0, 0]
                    prices[code] = c
                (root / "bars" / f"{d}.json").write_text(json.dumps(rows))
            for month in {f"{d:%Y-%m}" for d in days}:
                (root / "master" / f"{month}.json").write_text(json.dumps(dict.fromkeys(prices, "0111")))
            (root / "topix.json").write_text(json.dumps({str(d): [100 + n, 100.5 + n] for n, d in enumerate(days)}))
            original = swing.BOOTSTRAP
            swing.BOOTSTRAP = 200
            try:
                report = swing.run(root, root / "out")
            finally:
                swing.BOOTSTRAP = original
            self.assertEqual(set(report["setups"]), {"A", "B", "C"})
            self.assertTrue(any(v["trades"] for v in report["setups"].values()))
            lines = (root / "out" / "trades.csv").read_text().splitlines()
            self.assertEqual(len(lines) - 1, sum(v["trades"] for v in report["setups"].values()))
            for v in report["setups"].values():
                self.assertEqual(set(v["criteria"]), {"1_trades_300", "2_return_positive", "3_beats_topix",
                                                      "4_beats_random", "5_four_of_five_years",
                                                      "6_double_cost_positive"})


class BootstrapTest(unittest.TestCase):
    def test_lower_bound_is_deterministic_and_below_mean(self):
        groups = {f"m{n}": [0.01 * (n % 5 - 1)] * 3 for n in range(30)}
        first = swing.lower_bound(groups, random.Random(1))
        self.assertEqual(first, swing.lower_bound(groups, random.Random(1)))
        self.assertLess(first, 0.01)


if __name__ == "__main__":
    unittest.main()
