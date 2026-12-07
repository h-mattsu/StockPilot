from datetime import date, datetime, time
import json
import os
from pathlib import Path
import tempfile
import unittest

from stockpilot import swing_data
from stockpilot.market import JAPAN

D1, D2, D3, D4 = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)
SPLIT = D3  # 1:2 split on D3: J-Quants halves every earlier price once it is fetched after D3


class Market:
    """One issue whose raw price is 1000 before the split and 500 from it; adjusted prices depend on fetch time."""

    def __init__(self):
        self.now = D1
        self.requests = []

    def calendar(self, start, end):
        return {d: True for d in (D1, D2, D3, D4) if start <= d <= end}

    def records(self, path, params):
        self.requests.append((path, params))
        if path == "/equities/master":
            return iter([dict(Code="10000", ProdCat="011", Mkt="0111")])
        if path.startswith("/indices"):
            return iter([dict(Date=str(d), O=1, C=1) for d in (D1, D2, D3, D4)])
        day = date.fromisoformat(params["date"])
        raw = 1000.0 if day < SPLIT else 500.0
        f = 0.5 if day < SPLIT <= self.now else 1.0
        return iter([dict(Code="10000", AdjO=raw * f, AdjH=raw * f, AdjL=raw * f, AdjC=raw * f, AdjVo=100 / f,
                          Va=1e8, C=raw, UL="0", LL="0", AdjFactor=0.5 if day == SPLIT else 1)])


def closes(root, first=None, last=None):
    sessions, bars, _, _ = swing_data.load(root, first, last)
    return {d: (b["10000"][3], b["10000"][4]) for d, b in bars()}


class AdjustmentTests(unittest.TestCase):
    def test_split_after_a_daily_fetch_is_applied_to_earlier_files(self):
        market = Market()
        with tempfile.TemporaryDirectory() as root:
            for day in (D1, D2, D3, D4):
                market.now = day
                swing_data.fetch(market, root, D1, day, log=lambda m: None, today=day)
            self.assertEqual(closes(root), {D1: (500.0, 200.0), D2: (500.0, 200.0), D3: (500.0, 100.0),
                                            D4: (500.0, 100.0)})
            # A window that ends before the split keeps the prices of that time, as when it was recorded.
            self.assertEqual(closes(root, D1, D2), {D1: (1000.0, 100.0), D2: (1000.0, 100.0)})
            self.assertEqual(json.loads((Path(root) / "factors.json").read_text())[str(D3)], {"10000": 0.5})

    def test_files_fetched_after_the_split_are_not_adjusted_twice(self):
        market = Market()
        market.now = D4
        with tempfile.TemporaryDirectory() as root:
            swing_data.fetch(market, root, D1, D4, log=lambda m: None, today=D4)
            self.assertEqual({d: c for d, (c, _) in closes(root).items()}, {D: 500.0 for D in (D1, D2, D3, D4)})

    def test_missing_factors_are_requested_for_files_saved_before_fetch_dates_were_kept(self):
        market = Market()
        with tempfile.TemporaryDirectory() as root:
            for day in (D1, D2, D3):
                market.now = day
                swing_data.fetch(market, root, D1, day, log=lambda m: None, today=day)
            for name in ("fetched.json", "factors.json"):  # a cache from before this change
                (Path(root) / name).unlink()
            fetched = {D1: D1, D2: D2, D3: D3}
            market.now = D4
            market.requests.clear()
            for day, on in fetched.items():
                stamp = datetime.combine(on, time(18), JAPAN.timezone).timestamp()
                os.utime(Path(root) / "bars" / f"{day}.json", (stamp, stamp))
            swing_data.fetch(market, root, D1, D4, log=lambda m: None, today=D4)
            asked = [p["date"] for path, p in market.requests if path == "/equities/bars/daily"]
            self.assertEqual(sorted(asked), [str(D2), str(D3), str(D4)])
            self.assertEqual(closes(root)[D1], (500.0, 200.0))


if __name__ == "__main__":
    unittest.main()
