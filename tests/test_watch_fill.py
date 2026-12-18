import json
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from stockpilot import watch_fill as wf
from stockpilot import watchlist as watch

DAY = date(2026, 12, 17)


def history(close, n=30):
    """Bars (date, o, h, l, c, raw close) ending on DAY; lows 2% under the close."""
    return [(DAY - timedelta(days=n - 1 - i), close, close, close * 0.98, close, close) for i in range(n)]


def entry(code, below=900.0, until="2027-01-29"):
    return dict(code=code, name=f"N{code}", added_on="2026-12-01", buy=dict(below_sma=20),
                cancel=dict(below=below, until=until), plan=dict(target_pct=3.0, stop_pct=-5.0, max_sessions=3))


def top(codes, reserve=()):
    row = lambda i, c: dict(place=i, code=c, name=f"N{c}", forward_per=8.0, pbr=1.0, change_20_pct=-3.0)
    return dict(entries=[row(i, c) for i, c in enumerate(codes, 1)],
                reserve=[row(i, c) for i, c in enumerate(reserve, len(codes) + 1)])


class FillTest(TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "watchlist.json"

    def write(self, entries, size=4):
        self.path.write_text(json.dumps(dict(rules=dict(max_entries=size), entries=entries)))

    def fill(self, picks, prices, held=(), earnings=None):
        bars = {c: history(p) for c, p in prices.items()}
        with patch.object(wf, "recent_bars", lambda cache, codes, day: {c: bars.get(c, []) for c in codes}):
            return wf.fill(self.path, picks, "cache", DAY, set(held), earnings_for=earnings or (lambda code: None))

    def test_ended_dropped_and_list_filled(self):
        self.write([entry("10000"), entry("20000", below=1100.0), entry("30000", until="2026-12-16")])
        added, removed = self.fill(top(["10000", "40000", "50000", "60000"], ["70000"]),
                                   {"10000": 1000.0, "20000": 1000.0, "30000": 1000.0, "40000": 1000.0,
                                    "50000": 1000.0, "60000": 1000.0, "70000": 1000.0}, held={"50000"})
        self.assertEqual([e.code for e in removed], ["20000", "30000"])
        self.assertIn("1,100円を下回った", removed[0].removed_reason)
        self.assertEqual([e.code for e in added], ["40000", "60000", "70000"])
        self.assertIn("控え", added[2].reasons[0])
        rules, entries = watch.load(self.path)
        active = [e for e in entries if e.removed_on is None]
        self.assertEqual(len(active), 4)
        new = added[0]
        self.assertEqual(new.buy, dict(below_sma=20))
        self.assertEqual(new.cancel["below"], 931.0)  # 20-day low 980 x 0.95
        self.assertEqual(new.cancel["until"], DAY + timedelta(days=42))
        self.assertEqual(new.plan["stop_pct"], -5.0)

    def test_results_in_the_holding_days_skipped(self):
        self.write([], size=2)
        soon = dict(estimated_date=DAY + timedelta(days=4))
        added, _ = self.fill(top(["40000", "50000", "60000"]), {"40000": 1000.0, "50000": 1000.0, "60000": 1000.0},
                             earnings=lambda code: soon if code == "40000" else None)
        self.assertEqual([e.code for e in added], ["50000", "60000"])

    def test_a_stock_that_hardly_moves_is_not_added(self):
        self.write([], size=2)
        still = [(b[0], 1000.0, 1001.0, 999.0, 1000.0, 1000.0) for b in history(1000.0)]  # 0.2% a day
        bars = {"40000": still, "50000": history(1000.0)}
        with patch.object(wf, "recent_bars", lambda cache, codes, day: {c: bars.get(c, []) for c in codes}):
            added, _ = wf.fill(self.path, top(["40000", "50000"]), "cache", DAY, set(), earnings_for=lambda code: None)
        self.assertEqual([e.code for e in added], ["50000"])

    def test_full_list_unchanged(self):
        self.write([entry("10000")], size=1)
        before = self.path.read_text()
        added, removed = self.fill(top(["40000"]), {"10000": 1000.0, "40000": 1000.0})
        self.assertEqual((added, removed), ([], []))
        self.assertEqual(self.path.read_text(), before)

    def test_no_price_today_not_added(self):
        self.write([], size=2)
        added, _ = self.fill(top(["40000"]), {})
        self.assertEqual(added, [])
