from datetime import date, timedelta
from unittest import TestCase

from stockpilot import mini_swing as ms


def bar(o, h, l, c):
    return [o, h, l, c, 0, 1e9, c, None, False]


class IndicatorTest(TestCase):
    def test_ema_starts_from_the_simple_mean(self):
        self.assertEqual(ms.ema([1, 2, 3, 6], 3), [2, 4])

    def test_macd_of_a_straight_line_is_flat(self):
        # An EMA trails a line of slope 1 by (n - 1) / 2: MACD = 12.5 - 5.5 = 7, the signal the same.
        hist = ms.macd_histogram([100 + i for i in range(120)])
        self.assertEqual(len(hist), 120 - 33)
        self.assertAlmostEqual(hist[-1], 0)

    def test_macd_rises_when_a_fall_slows(self):
        falling = [1000 - 5 * i for i in range(100)]
        self.assertGreater(ms.macd_histogram(falling + [falling[-1]] * 5)[-1], 0)
        self.assertLess(ms.macd_histogram(falling + [falling[-1] - 20 * i for i in range(1, 6)])[-1], 0)

    def test_atr_counts_the_gap(self):
        history = [bar(100, 101, 99, 100)] * 14 + [bar(90, 91, 89, 90)]
        self.assertAlmostEqual(ms.atr_share(history), (13 * 2 + 11) / 14 / 90)


def pools(days=3400, every=7):
    """The low-RSI stock gains, the high-MACD stock loses, the rest are flat; the ATR limit fills where the page's not."""
    out = {}
    for n in range(0, days, every):
        d = date(2017, 7, 3) + timedelta(days=n)
        pool = []
        for i in range(6):
            end = 101.0 if i == 5 else 99.0 if i == 4 else 100.0
            path = [bar(100, 100, 98.5, end)] * 4
            pool.append(dict(gap=-0.01 * (i + 1), P1=(100.0, end, "close"), day=(100.0, end, "close"), rsi=60 if i == 4 else 50 - i,
                             hist=0.01 if i == 4 else -0.001 * i, hist_change=0.0, atr=0.02, range=0.02,
                             depth=0.02 if i else 0.01, bar=bar(100, 100, 100, 100.0), path=path))
        out[d] = pool
    return out


class ScoreTest(TestCase):
    def test_multiple_matches_the_mean_depth(self):
        # Mean page depth 11/6 = 1.83% over an ATR of 2% is 0.917: 0.9 to the nearest 0.05.
        self.assertEqual(ms.atr_multiple(pools()), 0.9)

    def test_verdicts(self):
        verdicts, table = ms.score_v7(pools(), 0.5)
        self.assertEqual((verdicts["rsi_low"], verdicts["macd_high"]), ("良い", "悪い"))
        part = table["all/P1/0"]
        self.assertEqual(part["limit"]["atr"]["B"]["fill_pct"], 100.0)  # limit 99, low 98.5
        self.assertEqual(part["limit"]["page"]["B"]["fill_pct"], 16.7)  # 98 is not reached
        self.assertEqual(part["versus"]["rsi_low"]["years_positive"], 5)

    def test_same_rows_are_no_difference(self):
        rows = [(d, 0.01) for d in pools()]
        self.assertEqual(ms.v7_compare(rows, rows)[0], "差を確認できない")
