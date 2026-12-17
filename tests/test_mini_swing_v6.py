from datetime import date, timedelta
from unittest import TestCase

from stockpilot import mini_swing as ms


def bar(close, low_gap):
    # [open, high, low, close, volume, turnover, raw close, upper, lower-limit flag]
    return [close, close * 1.01, close * (1 - low_gap), close, 0, 1e9, close, None, False]


class PageDepthTest(TestCase):
    def test_deepest_depth_filled_on_forty_percent(self):
        # Lows 2.5% under the close every day: -0.5/-1/-2% go through, -3% never.
        self.assertEqual(ms.page_depth([bar(1000.0, 0.025)] * 61), 0.02)

    def test_touching_is_not_filled(self):
        # Lows exactly at the -1% limit (990): only -0.5% counts.
        self.assertEqual(ms.page_depth([bar(1000.0, 0.01)] * 61), 0.005)

    def test_needs_sixty_pairs(self):
        self.assertIsNone(ms.page_depth([bar(1000.0, 0.02)] * 60))

    def test_limit_in_that_days_yen(self):
        b = bar(500.0, 0.0)
        b[6] = 1000.0  # a 2-for-1 split later: raw 1,000 yen, adjusted 500
        self.assertEqual(ms.limit_price(b, 0.01), 495.0)  # 990 yen raw, back on the adjusted basis


def day(i):
    return date(2017, 1, 2) + timedelta(days=i)


class V6ScoreTest(TestCase):
    def trades(self):
        limit, order, boj = [], {}, {"P1_open": [], "day_open": []}
        for k in range(0, 3650, 7):
            d = day(k)
            # The page's limit always fills at 99 and sells at 101; the fixed one never fills.
            limit.append((d, "P1", (99.0, 101.0, "close"), None, 0.02))
            limit.append((d, "day", (99.0, 100.0, "close"), None, 0.02))
            # The most-below stock gains; the hash order picks the others first.
            pool = [(f"{c}0", -0.01 * (c + 1), (100.0, 100.0, "close"), (100.0, 100.0, "close")) for c in range(5)]
            pool[-1] = (pool[-1][0], -0.2, (100.0, 105.0, "target"), (100.0, 101.0, "close"))
            order[d] = pool
            boj["P1_open"].append((d, 100.0, 97.0 if k % 2 else 101.0, "close", False, bool(k % 2), bool(k % 2)))
            boj["day_open"].append((d, 100.0, 100.0, "close", False, False, False))
        return dict(limit=limit, order=order, boj=boj)

    def test_verdicts(self):
        verdicts, table = ms.score_v6(self.trades())
        self.assertEqual(verdicts["limit_P1"], "ページの規則の方が良い")
        self.assertEqual(verdicts["order_P1"], "ページの順の方が良い")
        self.assertEqual(verdicts["boj_P1_open"], "発表日は見送ると良くなる")
        self.assertTrue(verdicts["boj_day_open"].startswith("差を確認できない"))
        self.assertEqual(table["0.0005"]["limit"]["P1"]["fill_pct"], dict(page=100.0, fixed=0.0))
