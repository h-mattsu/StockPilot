from datetime import date, datetime, timedelta
from decimal import Decimal as D
import unittest
from unittest.mock import Mock

from stockpilot.backtest import replay
from stockpilot.history import Quote, attach_qualitative
from stockpilot.market import JAPAN, MarketDataError
from stockpilot.overseas import context, guard, overnight, read_series
from stockpilot.quantitative import dated_inputs
from stockpilot.supply import (
    evaluate, fetch_all, investor_flows, margin, margin_alert, short_positions, short_ratio,
)


def jst(day, hour):
    return datetime(day.year, day.month, day.day, hour, tzinfo=JAPAN.timezone)


class OverseasTests(unittest.TestCase):
    def test_csv_skips_holidays_and_rejects_other_formats(self):
        csv = b"observation_date,SP500\n2026-01-16,100\n2026-01-19,.\n2026-01-20,98\n"
        values = read_series(Mock(return_value=csv), "SP500", date(2026, 1, 1), date(2026, 1, 31))
        self.assertEqual(values, {date(2026, 1, 16): D(100), date(2026, 1, 20): D(98)})
        with self.assertRaises(ValueError):
            read_series(Mock(return_value=b"<html>"), "SP500", date(2026, 1, 1), date(2026, 1, 31))

    def test_decision_sees_only_closed_sessions_and_preopen_sees_the_night(self):
        days = [date(2026, 1, 5) + timedelta(days=n) for n in range(12) if (date(2026, 1, 5) + timedelta(days=n)).weekday() < 5]
        data = {"SP500": {day: D(100) for day in days}}
        data["SP500"][date(2026, 1, 15)] = D(97)  # Thursday in New York
        items, missing = context(data, jst(date(2026, 1, 15), 17))
        # At 17:00 JST on the 15th only the 14th's US close is known.
        self.assertEqual((items["SP500"]["date"], missing), (date(2026, 1, 14), []))
        moves = overnight(data, jst(date(2026, 1, 15), 17), date(2026, 1, 16))
        self.assertEqual(moves["moves"]["SP500"]["change_pct"], D("-3.00"))
        self.assertEqual(guard(moves, {"sp500_drop_pct": 2}), ["前夜のS&P500が-3.00%"])
        self.assertEqual(guard(moves, {"sp500_drop_pct": 5}), [])
        # Over a weekend both Friday's session and nothing else are new by Monday 08:00 JST.
        weekend = overnight(data, jst(date(2026, 1, 16), 17), date(2026, 1, 19))
        self.assertEqual(weekend["moves"]["SP500"]["observations"], 1)


class GuardReplayTests(unittest.TestCase):
    def test_guard_cancels_purchases_after_a_us_selloff(self):
        start = date(2024, 1, 1)
        sessions = [start + timedelta(days=i) for i in range(355)]
        config = dict(calibration_start=str(start), calibration_end=str(sessions[200]),
                      as_of_universe=str(start), validation_windows=[[str(sessions[203]), str(sessions[204])]],
                      universe={"x": {"peer": "peer", "lot": 1}}, benchmark="market", benchmark_lot=1,
                      cash_yen=100000, fee_bps=10, max_weight_pct=45, max_loss_pct=12, sizing_horizon=20)
        flat = lambda: {d: Quote(D(100), D(101), D(99), D(100), D(1)) for d in sessions}
        series = {"x": {d: Quote(D(100+i), D(102+i), D(99+i), D(101+i), D(1)) for i, d in enumerate(sessions)},
                  "peer": flat(), "market": flat()}
        inputs = dated_inputs(sessions, series, config)
        attach_qualitative(inputs, config)
        plain = replay(sessions, series, config, inputs, None)
        bought = plain["windows"][0]["strategies"]["quantitative"]["trades"]
        self.assertTrue(bought and bought[0]["date"] == str(sessions[204]))
        us = {"SP500": {d: D(100) for d in sessions}}
        us["SP500"][sessions[203]] = D(96)
        config["overnight_guard"] = {"sp500_drop_pct": 2}
        guarded = replay(sessions, series, config, inputs, None, overseas=us)
        trades = guarded["windows"][0]["strategies"]["quantitative"]["trades"]
        self.assertNotIn(str(sessions[204]), [t["date"] for t in trades])
        signal = next(s for s in guarded["windows"][0]["signals"]
                      if s["strategy"] == "quantitative" and s["execution_date"] == str(sessions[204]))
        self.assertEqual(signal["preopen_check"]["cancelled_purchases"], ["前夜のS&P500が-4.00%"])
        # Baseline strategies are not guarded.
        self.assertEqual(guarded["windows"][0]["strategies"]["buy_and_hold"],
                         plain["windows"][0]["strategies"]["buy_and_hold"])
        with self.assertRaises(ValueError):
            replay(sessions, series, config, inputs, None)


class SupplyTests(unittest.TestCase):
    cutoff = jst(date(2026, 10, 30), 17)

    def test_margin_uses_publication_time_and_weekly_estimate(self):
        rows = [
            {"Date": "2026-09-25", "PubDate": None, "IssType": "2", "LongVol": 1000, "ShrtVol": 500},
            {"Date": "2026-10-28", "PubDate": "2026-10-29", "IssType": "2", "LongVol": 1500, "ShrtVol": 300},
            {"Date": "2026-10-29", "PubDate": "2026-10-30", "IssType": "2", "LongVol": 1600, "ShrtVol": 400},
        ]
        result = margin(rows, self.cutoff, average_volume=D(100))
        self.assertEqual((result["date"], result["long_short_ratio"]), ("2026-10-29", D("4.00")))
        self.assertEqual((result["long_change_4w_pct"], result["short_change_4w_pct"]), (D("60.0"), D("-20.0")))
        self.assertEqual(result["long_to_average_volume_days"], D("16.0"))
        # The 10-30 release (16:30) is not yet out at 16:00.
        self.assertEqual(margin(rows, jst(date(2026, 10, 30), 16))["date"], "2026-10-28")
        # Weekly rows become usable on the second weekday after the reference Friday.
        self.assertIn("missing", margin(rows[:1], jst(date(2026, 9, 28), 17)))
        self.assertEqual(margin(rows[:1], jst(date(2026, 9, 29), 17))["time_basis"], "weekly_estimate")

    def test_short_selling_and_alerts(self):
        rows = [{"Date": f"2026-10-{d:02}", "S33": "3650", "SellExShortVa": 600, "ShrtWithResVa": 300,
                 "ShrtNoResVa": 100} for d in (28, 29, 30)]
        result = short_ratio(rows, self.cutoff)
        # The 10-30 ratio is published after the 17:00 decision.
        self.assertEqual((result["date"], result["short_ratio_pct"]), ("2026-10-29", D("40.0")))
        reports = [
            {"DiscDate": "2026-10-01", "CalcDate": "2026-09-30", "SSName": "A", "DICName": "", "FundName": "",
             "ShrtPosToSO": "0.0060"},
            {"DiscDate": "2026-10-20", "CalcDate": "2026-10-19", "SSName": "A", "DICName": "", "FundName": "",
             "ShrtPosToSO": "0.0049"},
            {"DiscDate": "2026-10-21", "CalcDate": "2026-10-20", "SSName": "B", "DICName": "", "FundName": "",
             "ShrtPosToSO": "0.0100"},
            # Older than 90 days at the cutoff: drops out, as in the replay's S3.
            {"DiscDate": "2026-07-01", "CalcDate": "2026-06-30", "SSName": "C", "DICName": "", "FundName": "",
             "ShrtPosToSO": "0.0200"},
        ]
        positions = short_positions(reports, self.cutoff)
        # Each holder's latest report is summed, including A's 0.49% (the same S3 as supply_backtest).
        self.assertEqual((positions["reported_short_pct_of_shares"], positions["holders"]), (D("1.49"), 1))
        self.assertEqual(positions["change_4w_pp"], D("0.89"))
        alert = margin_alert([{"PubDate": "2026-10-20", "PubReason": {"DailyPublication": "1", "Restricted": "0"},
                               "SLRatio": "250.5", "LongOutRatio": "3.1", "ShrtOutRatio": "1.2"}], self.cutoff)
        self.assertEqual((alert["designated"], alert["reasons"]), (True, ["DailyPublication"]))
        self.assertFalse(margin_alert([], self.cutoff)["designated"])

    def test_investor_flows_filter_section_and_sum_four_weeks(self):
        rows = [{"PubDate": f"2026-10-{d:02}", "StDate": "x", "EnDate": f"2026-10-{d-3:02}", "Section": "TSEPrime",
                 "FrgnBal": 100 * n, "IndBal": -50} for n, d in enumerate((8, 15, 22, 29, 30), 1)]
        rows.append({**rows[0], "Section": "TSEStandard", "FrgnBal": 999})
        result = investor_flows(rows, jst(date(2026, 10, 29), 17))
        self.assertEqual(result["flows"]["Frgn"]["net_thousand_yen"], D(400))
        self.assertEqual(result["flows"]["Frgn"]["net_4w_thousand_yen"], D(1000))
        self.assertIsNone(result["flows"]["InvTr"]["net_4w_thousand_yen"])
        self.assertIn("missing", investor_flows(rows, self.cutoff, section="Other"))

    def test_evidence_keeps_the_margin_time_basis(self):
        """Margin carries its own time_basis; evidence used to pass it twice and lose all supply data."""
        from unittest.mock import patch
        from stockpilot.evidence import supply_demand

        rows = {"margin": [{"Date": "2026-10-23", "PubDate": "2026-10-27", "IssType": "2", "LongVol": 1000,
                            "ShrtVol": 500}]}
        source = Mock()
        source.issues.return_value = {}
        with patch("stockpilot.supply.fetch_all", return_value=(rows, [])):
            items, missing = supply_demand(source, "72030", self.cutoff, None)
        self.assertEqual([(i["kind"], i["time_basis"]) for i in items], [("margin", "published")])
        self.assertNotIn("time_basis", " ".join(missing))

    def test_plan_errors_are_reasons_not_failures(self):
        source = Mock()
        source.records.side_effect = MarketDataError("J-Quants /markets/margin-interest returned HTTP 403")
        rows, missing = fetch_all(source, "72030", "3700", date(2026, 7, 1), date(2026, 10, 30))
        self.assertEqual(rows, {})
        self.assertIn("margin: J-Quantsの契約プラン外（Standard以上が必要）", missing)
        self.assertIn("investor_types: J-Quantsの契約プラン外（Light以上が必要）", missing)
        summary, gaps = evaluate({"margin": [{"Date": "2026-10-01", "PubDate": "2026-10-02"}]}, self.cutoff)
        self.assertEqual(summary, {})
        self.assertTrue(gaps[0].startswith("margin: 応答の形式"))


if __name__ == "__main__":
    unittest.main()
