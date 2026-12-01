from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import random
import tempfile
import unittest

from stockpilot import swing, swing_ledger
from stockpilot.market import JAPAN, MarketDataError

CODES = [f"{n}0000" for n in range(1, 13)]


class FakeSource:
    """Serves a deterministic random market through the J-Quants calls that swing_data.fetch uses."""

    def __init__(self, end):
        days, d = [], end
        while len(days) < 340:
            if d.weekday() < 5:
                days.append(d)
            d -= timedelta(days=1)
        self.days = sorted(days)
        rng, price, self.bars = random.Random(5), dict.fromkeys(CODES, 500.0), {}
        for day in self.days:
            rows = []
            for code in CODES:
                o = price[code] * (1.05 if rng.random() < 0.04 else 1 + rng.gauss(0.001, 0.01))
                c = o * (1 + rng.gauss(0.002, 0.015))
                h, l = max(o, c) * 1.01, min(o, c) * 0.99
                vol = 1e6 * (4 if rng.random() < 0.06 else 1)
                rows.append(dict(Code=code, Date=str(day), UL="0", LL="0", **{k: Decimal(str(round(v, 4))) for k, v in
                            dict(AdjO=o, AdjH=h, AdjL=l, AdjC=c, AdjVo=vol, Va=1e9, C=c).items()}))
                price[code] = c
            self.bars[str(day)] = rows
        self.served = []
        self.window_start = None

    def calendar(self, start, end):
        if self.window_start and start < self.window_start:
            raise MarketDataError("J-Quants /markets/calendar returned HTTP 400")
        return {d: True for d in self.days if start <= d <= end}

    def records(self, path, params):
        self.served.append(path)
        if path == "/equities/master":
            return iter([dict(Code=c, Mkt="0111", ProdCat="011") for c in CODES])
        if path == "/indices/bars/daily/topix":
            return iter([dict(Date=str(d), O=Decimal(100 + n), C=Decimal(101 + n)) for n, d in enumerate(self.days)
                         if params["from"] <= str(d) <= params["to"]])
        return iter(self.bars.get(params["date"], []))


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = FakeSource(date(2026, 12, 10))

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, day):
        now = datetime.combine(day, datetime.min.time(), JAPAN.timezone) + timedelta(hours=18)
        return swing_ledger.record(self.source, self.root / "data", self.root / "ledger", day, now)

    def test_record_then_score(self):
        first = self.record(date(2026, 12, 1))
        self.assertEqual(set(first["signals"]), set(swing.SETUPS))
        self.assertFalse(first["late"])
        self.assertTrue(first["topix_above_sma200"])  # the fake TOPIX rises every day
        a = {row["code"] for row in first["signals"]["A"]}
        self.assertEqual({row["code"] for row in first["signals"]["A2"]}, a)
        with self.assertRaises(ValueError):
            self.record(date(2026, 12, 1))
        for day in (date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 7)):
            self.record(day)
        report = swing_ledger.score(self.root / "data", self.root / "ledger")
        self.assertEqual(report["days"], 5)
        self.assertEqual(report["signals_changed_since_recorded"], [])
        self.assertEqual(set(report["setups"]), set(swing.SETUPS))
        self.assertTrue(any(v["entered"] for v in report["setups"].values()))
        self.assertTrue(all(not v["checkpoint_reached"] for v in report["setups"].values()))

    def test_refuses_before_data_cut_and_before_start(self):
        with self.assertRaises(ValueError):
            swing_ledger.record(self.source, self.root / "data", self.root / "ledger", date(2026, 12, 2),
                                datetime(2026, 12, 2, 16, 0, tzinfo=JAPAN.timezone))
        with self.assertRaises(ValueError):
            self.record(date(2026, 11, 30))

    def test_missing_bars_are_not_cached(self):
        self.source.bars[str(date(2026, 12, 1))] = []
        with self.assertRaises(MarketDataError):
            self.record(date(2026, 12, 1))
        self.assertFalse((self.root / "data" / "bars" / "2026-12-01.json").exists())

    def test_later_days_fetch_only_new_sessions(self):
        self.record(date(2026, 12, 1))
        self.source.window_start = date(2026, 12, 1)  # the plan's history window has moved past the cache start
        self.record(date(2026, 12, 2))
        cached = json.loads((self.root / "data" / "sessions.json").read_text())
        self.assertEqual(cached[0], str(self.source.days[0]))
        self.assertEqual(cached[-1], "2026-12-02")
        topix = json.loads((self.root / "data" / "topix.json").read_text())
        self.assertIn(str(self.source.days[0]), topix)

    def test_late_record(self):
        now = datetime(2026, 12, 2, 9, 30, tzinfo=JAPAN.timezone)
        ledger = swing_ledger.record(self.source, self.root / "data", self.root / "ledger", date(2026, 12, 1), now)
        self.assertTrue(ledger["late"])


class RegimeTest(unittest.TestCase):
    def test_close_above_its_200_session_mean(self):
        days = [date(2025, 1, 1) + timedelta(days=n) for n in range(201)]
        topix = {d: [0, 100.0] for d in days[:200]}
        topix[days[200]] = [0, 90.0]
        out = swing.regime(days, topix)
        self.assertNotIn(198, out)
        self.assertFalse(out[199])  # equal to the mean is not above it
        self.assertFalse(out[200])


if __name__ == "__main__":
    unittest.main()
