import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

from stockpilot import mini_swing as ms
from stockpilot import us_overnight as uo

CSV = b"DATE,OPEN,HIGH,LOW,SPX\n12/10/2026,1,1,1,100\n12/11/2026,1,1,1,97\n12/14/2026,1,1,1,98.94\n"


class OvernightTest(TestCase):
    def test_cached_file_and_nights(self):
        path = Path(tempfile.mkdtemp()) / "us" / "SPX_History.csv"
        calls = []
        fetch = lambda url: calls.append(url) or CSV
        closes, digest = uo.spx(path, fetch=fetch)
        uo.spx(path, fetch=fetch)
        self.assertEqual(len(calls), 1)  # the copy is read after the first download
        nights = uo.Nights(uo.changes(closes))
        self.assertAlmostEqual(nights.before(date(2026, 12, 14)), -3.0)  # Monday in Tokyo: Friday in New York
        self.assertAlmostEqual(nights.before(date(2026, 12, 15)), 2.0)
        self.assertIsNone(nights.before(date(2026, 12, 25)))  # too far from the last US close

    def test_sector_response(self):
        days = [(date(2026, 1, 1 + i % 28), us, {"3650": (0.7 * us, 0.1, 0.6 * us)})
                for i, us in enumerate([-3, -1, 0, 1, 2] * 120)]
        out = uo.sector_response(days)
        self.assertEqual(out["3650"]["gap_per_pct"], 0.7)
        self.assertEqual(out["3650"]["after_drop"]["gap_pct"], -2.1)
        market = uo.market_by_night(days)
        self.assertEqual(market["≤-2%"]["days"], 120)
        self.assertEqual(market["≤-2%"]["intraday_up_pct"], 100)


def trade(day, buy, sell, us, s3=False):
    return (day, buy, sell, "close", s3, us)


class V5ScoreTest(TestCase):
    def rows(self, drop_sell):
        out = []
        for year in range(2017, 2027):
            for month in range(1, 13):
                if year == 2026 and month == 12:
                    continue
                out.append(trade(date(year, month, 2), 100, drop_sell, -2.5))
                out.append(trade(date(year, month, 3), 100, 100.5, 0.4))
                out.append(trade(date(year, month, 4), 100, 90, -3.0, s3=True))  # left out: S3 top 20%
        return out

    def test_worse_mornings_are_skipped(self):
        rows = self.rows(98.0)
        verdicts, table = ms.score_v5({n: rows for n in ("P1_open", "day_open", "P1_limit1", "day_limit1")})
        self.assertEqual(verdicts["P1_open"], "見送ると良くなる")
        self.assertEqual(table["P1_open"]["drop2"]["flagged_B"]["0.0005"]["n"], 59)

    def test_better_mornings_are_an_observation(self):
        rows = self.rows(102.0)
        verdicts, _ = ms.score_v5({n: rows for n in ("P1_open", "day_open", "P1_limit1", "day_limit1")})
        self.assertTrue(verdicts["day_open"].startswith("下げの朝の方が良い"))
