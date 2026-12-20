from datetime import date
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stockpilot import minute_data, minute_swing as mw


def bar(time, o, h, l, c):
    return time, o, h, l, c, 100.0


class FillTest(unittest.TestCase):
    def test_open_below_the_limit_buys_at_the_open(self):
        self.assertEqual(mw.fill([bar("09:00", 990, 995, 985, 990)], 1000), (0, 990, True))

    def test_touching_the_limit_is_not_a_fill(self):
        self.assertIsNone(mw.fill([bar("09:00", 1010, 1010, 1000, 1005)], 1000))

    def test_fills_at_the_limit_when_crossed_and_at_the_afternoon_open(self):
        self.assertEqual(mw.fill([bar("09:00", 1010, 1010, 1005, 1005), bar("09:05", 1004, 1004, 998, 999)], 1000),
                         (1, 1000, False))
        self.assertEqual(mw.fill([bar("11:29", 1010, 1010, 1005, 1005), bar("12:30", 996, 999, 995, 999)], 1000),
                         (1, 996, True))


class TradeTest(unittest.TestCase):
    def play(self, *bars, target=1.0, stop=-3.0, **more):
        bars = [bar("09:00", 1010, 1030, 999, 1001), *bars]
        return mw.trade(bars, mw.fill(bars, 1000), target, stop, **more)

    def test_a_high_before_the_fill_does_not_count(self):
        value, why = self.play(bar("15:30", 1005, 1005, 1005, 1005))
        self.assertEqual((round(value, 4), why), (0.005, "close"))
        self.assertEqual(self.play(bar("15:30", 1005, 1005, 1005, 1005), kind=True)[1], "target")

    def test_the_first_of_target_and_stop_wins(self):
        up, down = bar("10:00", 1005, 1011, 1004, 1008), bar("10:01", 1000, 1000, 960, 965)
        self.assertEqual(self.play(up, down)[1], "target")
        self.assertEqual(self.play(down, up)[1], "stop")

    def test_both_in_one_minute_is_the_stop(self):
        both = bar("10:00", 1000, 1020, 960, 1000)
        self.assertEqual(self.play(both)[1], "stop")
        self.assertEqual(self.play(both, kind=True)[1], "target")

    def test_the_target_itself_is_not_sold_and_a_gap_sells_the_stop_lower(self):
        self.assertEqual(self.play(bar("10:00", 1005, 1010, 1004, 1008))[1], "close")
        self.assertAlmostEqual(self.play(bar("12:30", 950, 955, 940, 950))[0], -0.05)

    def test_no_stop_and_no_target(self):
        value, why = self.play(bar("10:00", 1000, 1100, 900, 900), bar("15:30", 980, 980, 980, 980), target=None, stop=None)
        self.assertEqual((round(value, 4), why), (-0.02, "close"))

    def test_after_a_fall_of_two_percent(self):
        bars = [bar("09:00", 1010, 1010, 999, 1000), bar("09:10", 990, 990, 979, 985), bar("10:00", 990, 1012, 990, 1011)]
        self.assertEqual(mw.after_drop(bars, mw.fill(bars, 1000)), "+1%に届いた")
        self.assertIsNone(mw.after_drop(bars[:1] + bars[2:], mw.fill(bars, 1000)))


class ScoreTest(unittest.TestCase):
    def test_the_rule_needs_both_halves_and_the_lower_point(self):
        days = [date(2025, m, 1) for m in range(1, 13)] + [date(2026, m, 1) for m in range(1, 12)]
        self.assertEqual(mw.judged([(d, 0.01) for d in days])[0], 1)
        self.assertEqual(mw.judged([(d, -0.01) for d in days])[0], -1)
        self.assertEqual(mw.judged([(d, 0.01 if d.year == 2025 else -0.001) for d in days])[0], 0)

    def test_score_reports_every_comparison(self):
        rows = []
        for m in range(1, 12):
            for year in (2025, 2026):
                bars = [bar("09:00", 1010, 1010, 999, 1000), bar("10:00", 1000, 1012, 1000, 1011), bar("15:30", 1005, 1005, 1005, 1005)]
                rows.append(dict(day=date(year, m, 3), code="1", time="09:00", opening=False, buy=1000, bars=bars,
                                 filled=mw.fill(bars, 1000), daily=(1010, 1012, 999, 1005), limit=1000))
        out = mw.score(rows)
        self.assertEqual(out["verdicts"]["今の売り方"]["verdict"], "プラス")
        self.assertEqual(out["verdicts"]["利益確定なし"]["verdict"], "悪い")
        self.assertEqual(out["verdicts"]["損切り−2%"]["verdict"], "差を確認できない")
        self.assertEqual(out["reference"]["daily_bar_range"]["1.0"], (0.0, 100.0))


class OrderTest(unittest.TestCase):
    def test_sector_cap_results_and_distance(self):
        history = [(date(2026, 1, 1), 1000, 1010, 980, 1000, 1000.0)] * 85
        bars = {c: history for c in "abcdef"}
        rows = [dict(code=c, sector=s, tier=t) for c, s, t in
                (("a", "1", 0), ("b", "1", 0), ("c", "1", 0), ("d", "2", 0), ("e", "3", 2), ("f", "4", 1))]
        made = mw.daily_orders(rows, bars, lambda c: c == "d")
        self.assertEqual([c for c, _ in made], ["a", "b", "f"])
        self.assertEqual(made[0][1], 985)  # the deepest step whose price the low of 980 went under


class MinuteDataTest(unittest.TestCase):
    def test_monthly_file_replaces_the_daily_ones(self):
        files = [dict(Key=f"x/equities_bars_minute_{n}.csv.gz") for n in ("202611", "20261130", "20261201")]
        with TemporaryDirectory() as root:
            names = sorted(minute_data.wanted(files, root).values())
            self.assertEqual(names, ["equities_bars_minute_202611.csv.gz", "equities_bars_minute_20261201.csv.gz"])
            (Path(root) / names[0]).write_bytes(b"")
            self.assertEqual(len(minute_data.wanted(files, root)), 1)

    def test_rows_of_the_wanted_stock_days(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "m.csv.gz"
            with gzip.open(path, "wt") as out:
                out.write("Date,Time,Code,O,H,L,C,Vo,Va\n2026-12-18,09:01,13010,2,3,1,2,100,200\n"
                          "2026-12-18,09:00,13010,1,1,1,1,100,100\n2026-12-18,09:00,13020,1,1,1,1,100,100\n")
            got = minute_data.rows(path, {("2026-12-18", "13010")})
            self.assertEqual(list(got), [("2026-12-18", "13010")])
            self.assertEqual([b[0] for b in got["2026-12-18", "13010"]], ["09:00", "09:01"])


if __name__ == "__main__":
    unittest.main()
