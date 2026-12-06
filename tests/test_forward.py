from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest

from stockpilot import forward
from stockpilot.market import JAPAN

START = date(2021, 1, 4)
LAST = date(2025, 3, 31)


class FakeSource:
    """Weekday calendar; ``x`` rises faster than the market and its peer."""

    def __init__(self):
        days = [START + timedelta(days=i) for i in range((LAST - START).days + 1)]
        self.sessions = [d for d in days if d.weekday() < 5]
        self.paths = []

    def calendar(self, start, end):
        return {start + timedelta(days=i): (start + timedelta(days=i)).weekday() < 5
                for i in range((end - start).days + 1)}

    def issues(self, day):
        return {code: None for code in ("x0000", "peer0", "mkt00")}

    def disclosures(self, code):
        return []

    def records(self, path, params):
        self.paths.append(path)
        code = params["code"]
        start, end = date.fromisoformat(params["from"]), date.fromisoformat(params["to"])
        growth = {"x0000": D("1.002"), "peer0": D("1.0005"), "mkt00": D("1.0003")}[code]
        for i, day in enumerate(self.sessions):
            if start <= day <= end:
                close = (D(100) * growth ** i).quantize(D("0.1"))
                yield dict(Date=str(day), Code=code, AdjFactor=1, O=close, H=close + 1, L=close - 1, C=close)


CONFIG = dict(calibration_years=2, benchmark="mkt00", benchmark_lot=1,
              universe={"x0000": {"peer": "peer0", "lot": 1}}, cash_yen=100000, fee_bps=10,
              max_weight_pct=50, max_loss_pct=12, sizing_horizon=20)


def evening(day):
    return datetime.combine(day, datetime.min.time(), JAPAN.timezone).replace(hour=20)


class UniverseDateTests(unittest.TestCase):
    def test_weekend_universe_date_uses_the_previous_session(self):
        """2025-03-04 calibrates from 2023-03-04, a Saturday. J-Quants answers a holiday with the next session's
        list, so the master must be read for Friday 2023-03-03 instead."""
        from stockpilot.history import market_dataset

        source, asked = FakeSource(), []
        source.issues = lambda day: asked.append(day) or {code: None for code in ("x0000", "peer0", "mkt00")}
        config = forward.day_config(CONFIG, {}, date(2025, 3, 4))
        self.assertEqual(config["as_of_universe"], "2023-03-04")
        market_dataset(source, config, date(2025, 3, 4))
        self.assertEqual(asked, [date(2023, 3, 3)])


class SupplySource(FakeSource):
    """Adds margin balances and a short report; the other supply datasets answer like an unpaid plan."""

    def issues(self, day):
        from stockpilot.market import Issue
        self.issue_days = getattr(self, "issue_days", []) + [day]
        return {"x0000": Issue(name="x", in_scope=True, sector="3650", market="0111"), "peer0": None, "mkt00": None}

    def records(self, path, params):
        from stockpilot.market import MarketDataError
        if path == "/markets/margin-interest":
            return iter([dict(Date="2024-05-31", PubDate="2024-06-03", Code="x0000", IssType="2",
                              LongVol="9000", ShrtVol="3000")])
        if path == "/markets/short-sale-report":
            return iter([dict(DiscDate="2024-05-30", CalcDate="2024-05-29", Code="x0000", SSName="A",
                              DICName="-", FundName="-", ShrtPosToSO="0.0123")])
        if path.startswith("/markets/") or path.startswith("/equities/investor"):
            raise MarketDataError(f"J-Quants {path} returned HTTP 403")
        return super().records(path, params)


class SupplyInputTests(unittest.TestCase):
    def test_supply_summary_is_added_when_configured(self):
        source = SupplySource()
        day = date(2024, 6, 3)
        report = forward.prepare(source, dict(CONFIG, supply_demand=True), {}, day, evening(day))
        supply = report["input"]["symbols"]["x0000"]["supply_demand"]
        self.assertEqual(supply["margin"]["long_short_ratio"], 3.0)
        self.assertEqual(supply["short_positions"]["reported_short_pct_of_shares"], 1.23)
        self.assertTrue(any("Standard" in m for m in supply["missing"]))
        self.assertEqual(source.issue_days[-1], day)
        plain = forward.prepare(FakeSource(), CONFIG, {}, day, evening(day))
        self.assertNotIn("supply_demand", plain["input"]["symbols"]["x0000"])


class ForwardLedgerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.source = FakeSource()

    def tearDown(self):
        self.folder.cleanup()

    def prepare(self, day):
        report = forward.prepare(self.source, CONFIG, {}, day, evening(day))
        forward.write(self.root / "ledger" / str(day) / "input.json", report)
        return report

    def commit(self, day):
        report = forward.commit(self.source, self.root, day, evening(day))
        forward.write(self.root / "ledger" / str(day) / "decision.json", report)
        return report

    def test_calibration_ends_before_decision_day(self):
        report = self.prepare(date(2024, 6, 3))
        self.assertEqual(report["config"]["calibration_end"], "2024-06-02")
        self.assertEqual(report["config"]["calibration_start"], "2022-06-03")
        self.assertEqual(report["input_sha256"], forward.digest(report["input"]))
        with self.assertRaisesRegex(ValueError, "17時"):
            forward.prepare(self.source, CONFIG, {}, date(2024, 6, 3), evening(date(2024, 6, 3)).replace(hour=16))

    def test_ai_needs_evidence_that_exists_in_the_input(self):
        report = self.prepare(date(2024, 6, 3))
        ai = dict(input_sha256=report["input_sha256"], author="test", issues={
            "x0000": dict(view="allow", reason="上昇基調", evidence_ids=["input:metrics.momentum20_pct"],
                          forecast_pct={"5": 0.5})})
        forward.validate_ai(report, ai)
        ai["issues"]["x0000"]["evidence_ids"] = ["input:metrics.not_a_field"]
        with self.assertRaisesRegex(ValueError, "根拠ID"):
            forward.validate_ai(report, ai)
        ai["issues"]["x0000"]["evidence_ids"] = []
        with self.assertRaisesRegex(ValueError, "根拠ID"):
            forward.validate_ai(report, ai)
        ai["input_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "input_sha256"):
            forward.validate_ai(report, ai)

    def test_daily_cycle_rebuilds_positions_and_scores_matured_forecasts(self):
        first, second = date(2024, 6, 3), date(2024, 6, 4)
        self.prepare(first)
        report = self.commit(first)
        self.assertTrue(report["ai_missing"])
        self.assertEqual(report["execution_date"], "2024-06-04")
        self.assertEqual(report["strategies"]["buy_and_hold"]["actions"], {"x0000": "buy"})
        self.assertEqual(report["strategies"]["quantitative"]["actions"], {"x0000": "buy"})
        self.assertEqual(report["strategies"]["ai_assisted"]["actions"], {"x0000": "cash_wait"})
        with self.assertRaisesRegex(ValueError, "判断済み"):
            forward.commit(self.source, self.root, first, evening(first))

        prepared = self.prepare(second)
        forward.write(self.root / "ledger" / str(second) / "ai.json", dict(
            input_sha256=prepared["input_sha256"], author="test", issues={"x0000": dict(
                view="allow", reason="上昇基調", evidence_ids=["input:relative.market20_pp"],
                forecast_pct={"5": 1.0})}))
        late = datetime.combine(date(2024, 6, 5), datetime.min.time(), JAPAN.timezone).replace(hour=9)
        with self.assertRaisesRegex(ValueError, "寄付き"):
            forward.commit(self.source, self.root, second, late)
        report = self.commit(second)
        held = D(report["strategies"]["quantitative"]["positions_before"]["x0000"])
        self.assertGreater(held, 0)
        self.assertEqual(report["strategies"]["ai_assisted"]["actions"], {"x0000": "buy"})
        self.assertEqual(report["strategies"]["buy_and_hold"]["target_shares"], {})

        scorecard = forward.score(self.source, self.root, date(2024, 6, 12))
        self.assertEqual(scorecard["scored_through"], "2024-06-12")
        five = scorecard["summary"]["5"]
        self.assertEqual(five["count"], 2)
        self.assertEqual(five["ai_count"], 1)
        self.assertEqual(five["direction_ai"], {"called": 1, "hits": 1})
        self.assertEqual(scorecard["portfolio"]["issues"], [])
        strategies = scorecard["portfolio"]["strategies"]
        self.assertGreater(D(strategies["ai_assisted"]["positions"]["x0000"]), 0)
        self.assertEqual(len(strategies["buy_and_hold"]["trades"]), 1)
        json.dumps(scorecard)

    def test_etf_distributions_from_dividends_file_enter_scores_and_portfolio(self):
        config = dict(CONFIG, dividends=True)
        first = date(2024, 6, 3)
        report = forward.prepare(self.source, config, {}, first, evening(first))
        forward.write(self.root / "ledger" / str(first) / "input.json", report)
        self.commit(first)
        forward.write(self.root / "dividends.json",
                      {"mkt00": [{"ex_date": "2024-06-06", "amount_yen": 5, "source": "test"}]})

        scorecard = forward.score(self.source, self.root, date(2024, 6, 12))
        self.assertEqual(scorecard["dividend_basis"]["mkt00"]["source"], "config.dividend_overrides")
        row = next(r for r in scorecard["outcomes"] if r["horizon"] == 5)
        self.assertAlmostEqual(row["total_pct"], row["actual_pct"])
        entry = next(b for b in self.source.records("/equities/bars/daily", dict(
            code="mkt00", **{"from": "2024-06-04", "to": "2024-06-04"})))["O"]
        self.assertAlmostEqual(row["excess_pct"] - row["excess_total_pct"], float(500 / entry), places=6)
        self.assertIsNotNone(scorecard["summary"]["5"]["mean_total_pct"])
        etf = scorecard["portfolio"]["strategies"]["topix_etf"]
        held = etf["positions"]["mkt00"]
        self.assertEqual(D(etf["metrics"]["dividend_income_yen"]), D(held) * 5)

    def test_tampered_decision_is_detected(self):
        first, second = date(2024, 6, 3), date(2024, 6, 4)
        self.prepare(first)
        report = self.commit(first)
        report["strategies"]["quantitative"]["positions_before"] = {"x0000": "5"}
        forward.write(self.root / "ledger" / str(first) / "decision.json", report)
        self.prepare(second)
        with self.assertRaisesRegex(ValueError, "再現できません"):
            forward.commit(self.source, self.root, second, evening(second))


class RankTests(unittest.TestCase):
    def row(self, day, code, ai, excess, quant=0.0):
        return dict(date=day, code=code, horizon=5, ai_pct=ai, quant_pct=quant, excess_total_pct=excess)

    def test_ties_share_the_mean_rank(self):
        self.assertEqual(forward.ranks([3, 1, 3, 2]), [3.5, 1, 3.5, 2])

    def test_rank_ic_is_per_day_and_ignores_constant_forecasts(self):
        rows = [self.row("2026-12-04", c, ai, ex) for c, ai, ex in (("a", 1, 5), ("b", 0, 1), ("c", -1, -2))]
        rows += [self.row("2026-12-07", c, ai, ex) for c, ai, ex in (("a", 1, -3), ("b", 0, 0), ("c", -1, 4))]
        ic = forward.rank_ic(rows, "ai_pct")
        self.assertEqual((ic["days"], ic["positive_days"]), (2, 1))
        self.assertAlmostEqual(ic["mean"], 0.0)
        self.assertIsNone(forward.rank_ic(rows, "quant_pct"))  # the same forecast for every issue says nothing


if __name__ == "__main__":
    unittest.main()
