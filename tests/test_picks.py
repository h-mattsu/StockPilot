from datetime import date, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest

from stockpilot import picks

START = date(2025, 1, 6)
LAST = date(2025, 9, 30)


class FakeSource:
    """Weekday calendar; ``fast0`` rises faster than the benchmark ``mkt00``."""

    def __init__(self):
        days = [START + timedelta(days=i) for i in range((LAST - START).days + 1)]
        self.sessions = [d for d in days if d.weekday() < 5]

    def calendar(self, start, end):
        return {start + timedelta(days=i): (start + timedelta(days=i)).weekday() < 5
                for i in range((end - start).days + 1)}

    def disclosures(self, code):
        return []

    def records(self, path, params):
        code = params["code"]
        start, end = date.fromisoformat(params["from"]), date.fromisoformat(params["to"])
        growth = {"fast0": D("1.003"), "slow0": D("0.999"), "mkt00": D("1.001")}[code]
        for i, day in enumerate(self.sessions):
            if start <= day <= end:
                close = (D(1000) * growth ** i).quantize(D("0.1"))
                yield dict(Date=str(day), Code=code, AdjFactor=1, O=close, H=close, L=close, C=close)


def forecast(value):
    return {str(h): value for h in (5, 10, 20, 60, 120)}


def record(day="2025-01-06", recorded_at="2025-01-06T22:00:00+09:00"):
    return dict(
        date=day, recorded_at=recorded_at, source=dict(recommender="test"), budget_yen=10000,
        fee_bps_per_side=0, benchmark=dict(code="mkt00", lot=1),
        picks=[dict(rank=1, code="fast0", lot=1), dict(rank=2, code="slow0", lot=1)],
        criteria=dict(primary="60日超過"),
        claude=dict(views={c: dict(view="watch", reason="r", forecast_pct=forecast(0.0))
                           for c in ("fast0", "slow0", "mkt00")}))


class PicksLedgerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        (self.root / "records").mkdir()

    def tearDown(self):
        self.folder.cleanup()

    def save(self, name, value):
        (self.root / "records" / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")

    def test_budget_buys_whole_lots_including_cost(self):
        self.assertEqual(picks.shares_for(D(10000), D(1781), D("0.0022"), D(1)), 5)
        self.assertEqual(picks.shares_for(D(10000), D(411), D(0), D(10)), 20)
        self.assertEqual(picks.shares_for(D(10000), D(20000), D(0), D(1)), 0)

    def test_record_needs_views_for_every_pick_and_benchmark(self):
        bad = record()
        del bad["claude"]["views"]["slow0"]
        with self.assertRaisesRegex(ValueError, "全推奨銘柄"):
            picks.validate(bad)
        bad = record()
        bad["claude"]["views"]["fast0"]["forecast_pct"].pop("120")
        with self.assertRaisesRegex(ValueError, "forecast_pct"):
            picks.validate(bad)
        with self.assertRaisesRegex(ValueError, "タイムゾーン"):
            picks.validate(record(recorded_at="2025-01-06T22:00:00"))

    def test_scores_from_next_open_against_benchmark(self):
        self.save("a", record())
        report = picks.score(FakeSource(), self.root, date(2025, 9, 30))
        item = report["records"]["a"]
        self.assertEqual(item["entry_date"], "2025-01-07")
        self.assertFalse(item["recorded_late"])
        result = item["horizons"]["5"]
        # Entry at the 2025-01-07 open (index 1), exit at the close four sessions later (index 5).
        self.assertAlmostEqual(result["fast0"]["price_pct"], 100 * (1.003 ** 4 - 1), places=2)
        self.assertGreater(result["fast0"]["excess_net_pct"], 0)
        self.assertLess(result["slow0"]["excess_net_pct"], 0)
        self.assertNotIn("excess_net_pct", result["mkt00"])
        self.assertEqual(report["summary"]["5"]["picks"], 2)
        self.assertEqual(report["summary"]["5"]["beat_benchmark"], 1)
        self.assertEqual(report["summary"]["5"]["top_picks"], 1)
        self.assertIn("120", report["summary"])
        self.assertGreater(D(item["latest"]["results"]["fast0"]["pnl_yen"]), 0)

    def test_record_after_next_open_is_scored_but_excluded_from_summary(self):
        self.save("late", record(recorded_at="2025-01-07T09:30:00+09:00"))
        report = picks.score(FakeSource(), self.root, date(2025, 3, 31))
        self.assertTrue(report["records"]["late"]["recorded_late"])
        self.assertEqual(report["summary"], {})

    def test_horizon_not_reached_is_left_out(self):
        self.save("a", record(day="2025-09-01", recorded_at="2025-09-01T20:00:00+09:00"))
        report = picks.score(FakeSource(), self.root, date(2025, 9, 30))
        self.assertEqual(set(report["records"]["a"]["horizons"]), {"5", "10", "20"})

    def test_saved_record_is_valid(self):
        repo = Path(__file__).resolve().parents[1] / "docs" / "picks"
        self.assertTrue(picks.load(repo))


if __name__ == "__main__":
    unittest.main()
