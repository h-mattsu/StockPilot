from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D
import unittest

from stockpilot.backtest import Account, replay
from stockpilot.history import Quote, attach_qualitative
from stockpilot.quantitative import dated_inputs, digest, forward_return, price_features


def quote(open_price, close, factor="1"):
    opening, closing = D(open_price), D(close)
    return Quote(opening, max(opening, closing) + 1, min(opening, closing) - 1, closing, D(factor))


class BacktestTests(unittest.TestCase):
    def test_next_open_fees_and_split(self):
        sessions = [date(2025, 1, 2) + timedelta(days=i) for i in range(6)]
        bars = {day: quote(100, 110) for day in sessions}
        bars[sessions[1]] = quote(120, 120)
        bars[sessions[2]] = quote(60, 60, "0.5")
        for day in sessions[3:]:
            bars[day] = quote(60, 66)
        self.assertAlmostEqual(forward_return(sessions, bars, 0, 5), 0.1)
        self.assertIsNone(forward_return(sessions, bars, 1, 5))
        account = Account(D(2000))
        fee = D("0.001")
        units = {"x": D(1)}
        account.execute({"x": D(10)}, {"x": bars}, sessions[1], fee, units, "earlier")
        account.execute({}, {"x": bars}, sessions[2], fee, units, None)
        self.assertEqual(account.shares("x"), 20)
        account.execute({"x": D(0)}, {"x": bars}, sessions[3], fee, units, "earlier")
        self.assertEqual([t["price_yen"] for t in account.trades], [120, 60])
        self.assertEqual(account.trades[-1]["realized_pnl_yen"], D("-2.4"))
        self.assertEqual(account.cash, D("1997.6"))

    def test_missing_quote_leaves_position_and_records_reason(self):
        today = date(2025, 1, 3)
        account = Account(D(100), {"x": [[D(1), D(50)]]})
        account.execute({"x": D(0)}, {"x": {}}, today, D(0), {"x": D(1)}, "earlier")
        self.assertEqual(account.shares("x"), 1)
        self.assertIsNone(account.worth({"x": {}}, today))
        self.assertTrue(account.missing)

    def test_future_prices_do_not_change_inputs_and_hash_rejects_mismatch(self):
        start = date(2024, 1, 1)
        sessions = [start + timedelta(days=i) for i in range(355)]
        config = dict(calibration_start=str(start), calibration_end=str(sessions[200]),
                      as_of_universe=str(start), validation_windows=[[str(sessions[203]), str(sessions[204])]],
                      universe={"x": {"peer": "peer", "lot": 1}}, benchmark="market", benchmark_lot=1,
                      cash_yen=1000, fee_bps=10, max_weight_pct=45, max_loss_pct=12, sizing_horizon=20)
        series = {
            "x": {d: quote(str(100+i), str(101+i)) for i,d in enumerate(sessions)},
            "peer": {d: quote("100","100") for d in sessions},
            "market": {d: quote("100","100") for d in sessions},
        }
        partial = dated_inputs(sessions[:205], series, config)
        attach_qualitative(partial, config)
        series["x"][sessions[205]] = quote("1000","1000")
        full = dated_inputs(sessions, series, config)
        attach_qualitative(full, config)
        self.assertEqual(digest(partial), digest(full))
        original = replay(sessions, series, config, partial, None)
        self.assertEqual(len(original["windows"][0]["strategies"]["topix_etf"]["daily"]), 2)
        self.assertEqual(set(original["forward_outcomes"][0]["horizons"]), {"5","10","20","60","120"})
        tampered = deepcopy(partial)
        tampered[str(sessions[203])]["symbols"]["x"]["metrics"]["close_yen"] = 1
        with self.assertRaises(ValueError):
            replay(sessions, series, config, tampered, None)
        with self.assertRaises(ValueError):
            replay(sessions, series, config, partial, {})
        features = price_features(sessions, series["x"], 203)
        self.assertGreater(features["atr14_pct"], 0)


class FundamentalsOptionTests(unittest.TestCase):
    def test_option_adds_point_in_time_fields_and_requires_summaries(self):
        from stockpilot.fundamentals import Disclosure, Forecast
        from stockpilot.market import JAPAN
        from datetime import datetime

        start = date(2024, 1, 1)
        sessions = [start + timedelta(days=i) for i in range(230)]
        config = dict(calibration_start=str(start), calibration_end=str(sessions[200]),
                      as_of_universe=str(start), validation_windows=[[str(sessions[203]), str(sessions[204])]],
                      universe={"x": {"lot": 1}}, benchmark="market", benchmark_lot=1)
        series = {"x": {d: quote("100", "100") for d in sessions},
                  "market": {d: quote("100", "100") for d in sessions}}
        plain = dated_inputs(sessions, series, config)
        self.assertNotIn("fundamentals", plain[str(sessions[203])]["symbols"]["x"])
        config["fundamentals"] = True
        with self.assertRaises(ValueError):
            dated_inputs(sessions, series, config)
        fiscal = (date(2024, 1, 1), date(2024, 12, 31))
        published = datetime.combine(sessions[204], datetime.min.time().replace(hour=15), JAPAN.timezone)
        row = Disclosure("1", published, "FYFinancialStatements_Consolidated_JP", None, None,
                         D(1), D(1), D(1), (Forecast(*fiscal, "consolidated", "eps", D(5)),), "FY", *fiscal)
        enriched = dated_inputs(sessions, series, config, {"x": [row]})
        before, after = (enriched[str(d)]["symbols"]["x"]["fundamentals"] for d in sessions[203:205])
        # The 15:00 disclosure is visible at that day's 17:00 decision, not the day before.
        self.assertIsNone(before["valuation"]["forward_per"])
        self.assertEqual(after["valuation"]["forward_per"], 20.0)
        self.assertEqual(after["earnings"]["next_period_type"], "1Q")
