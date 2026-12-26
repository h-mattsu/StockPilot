from datetime import date, datetime, timedelta
from decimal import Decimal as D
import unittest
from unittest.mock import patch

from stockpilot.backtest import Account
from stockpilot.fundamentals import Disclosure, Forecast
from stockpilot.history import Quote
from stockpilot.jquants import JQuantsMarketData
from stockpilot.market import JAPAN
from stockpilot.quantitative import forward_return
from stockpilot.valuation import (
    dividend_schedule, estimated_ex_date, ex_date_for, ex_date_from_sessions, next_dividend, next_earnings,
    progress, snapshot, valuation,
)

FY25 = (date(2025, 4, 1), date(2026, 3, 31))
FY24 = (date(2024, 4, 1), date(2025, 3, 31))


def at(day, hour=15):
    return datetime(day.year, day.month, day.day, hour, tzinfo=JAPAN.timezone)


def statement(number, published, period, fiscal, sales, forecasts=(), **fields):
    return Disclosure(number, at(published), f"{period}FinancialStatements_Consolidated_JP", None, None,
                      D(sales), D(sales) / 10, D(sales) / 20, tuple(forecasts), period, *fiscal, **fields)


def forecast(fiscal, metric, amount, scope="consolidated"):
    return Forecast(*fiscal, scope, metric, D(amount))


def history():
    """Prior fiscal year 1Q and FY results, current year 1Q with guidance."""
    return [
        statement("a", date(2024, 8, 5), "1Q", FY24, 200),
        statement("b", date(2025, 5, 12), "FY", FY24, 1000,
                  [forecast(FY25, "sales", 1200), forecast(FY25, "operating_profit", 120),
                   forecast(FY25, "net_income", 60), forecast(FY25, "eps", 50),
                   forecast(FY25, "dividend_2q", 10, "company"),
                   forecast(FY25, "dividend_fy", 15, "company"),
                   forecast(FY25, "dividend_ann", 25, "company")],
                  dividends=(("2Q", D(8)), ("FY", D(12)))),
        statement("c", date(2025, 8, 4), "1Q", FY25, 360,
                  [forecast(FY25, "sales", 1200), forecast(FY25, "eps", 50),
                   forecast(FY25, "dividend_ann", 25, "company")],
                  owners_equity=D(80_000), shares_issued=D(1_100), treasury_shares=D(100)),
    ]


class ValuationTests(unittest.TestCase):
    def test_multiples_use_latest_guidance_and_fall_back_to_equity_per_share(self):
        factors = {date(2025, 1, 1) + timedelta(days=n): D(1) for n in range(300)}
        result = valuation(history(), D(1000), date(2025, 9, 1), factors)
        self.assertEqual(result["forward_per"], D("20.00"))
        self.assertEqual(result["forward_dividend_yield_pct"], D("2.500"))
        self.assertEqual(result["book"]["basis"], "owners_equity_per_share")
        self.assertEqual(result["pbr"], D("12.50"))
        self.assertEqual(result["market_value_yen"], D(1_000_000))

    def test_split_after_disclosure_withholds_per_share_values(self):
        factors = {date(2025, 1, 1) + timedelta(days=n): D(1) for n in range(300)}
        factors[date(2025, 8, 20)] = D("0.5")
        result = valuation(history(), D(500), date(2025, 9, 1), factors)
        self.assertIsNone(result["forward_per"])
        self.assertIsNone(result["pbr"])
        self.assertTrue(any("株式分割" in gap for gap in result["missing"]))
        # Without price history from the disclosure date the split check cannot pass.
        self.assertIsNone(valuation(history(), D(500), date(2025, 9, 1), {})["forward_per"])

    def test_progress_compares_with_same_quarter_last_year(self):
        result = progress(history())
        sales = result["metrics"]["sales"]
        self.assertEqual((result["period_type"], result["standard_pace_pct"]), ("1Q", 25))
        self.assertEqual(sales["progress_pct"], D("30.0"))
        self.assertEqual(sales["prior_year_progress_pct"], D("20.0"))
        self.assertEqual(sales["difference_pp"], D("10.0"))
        # Operating profit has only the full-year guidance from the FY results.
        self.assertEqual(result["metrics"]["operating_profit"]["progress_pct"], D("30.0"))

    def test_next_earnings_uses_last_years_date_or_the_45_day_rule(self):
        result = next_earnings(history(), date(2025, 9, 1))
        self.assertEqual(result["next_period_type"], "2Q")
        self.assertEqual(result["basis"], "period_end_plus_45_days")
        self.assertEqual(result["estimated_date"], date(2025, 9, 30) + timedelta(days=45))
        rows = history() + [statement("d", date(2024, 11, 6), "2Q", FY24, 500)]
        result = next_earnings(rows, date(2025, 9, 1))
        self.assertEqual((result["estimated_date"], result["basis"]),
                         (date(2025, 11, 6), "same_quarter_previous_year"))
        self.assertFalse(result["overdue"])
        # 2025-01-31 (Friday) a year later is Saturday 2026-01-31; move to Friday 1/30.
        fy25_3q = statement("f", date(2025, 1, 31), "3Q", FY24, 700)
        rows = [fy25_3q, statement("g", date(2025, 11, 6), "2Q", FY25, 600)]
        self.assertEqual(next_earnings(rows, date(2026, 1, 19))["estimated_date"], date(2026, 1, 30))
        future = history() + [statement("e", date(2025, 11, 1), "2Q", FY25, 600)]
        self.assertEqual(next_earnings([r for r in future if r.published_at <= at(date(2025, 9, 1))],
                                       date(2025, 9, 1))["next_period_type"], "2Q")

    def test_a_corrected_statement_filed_later_does_not_move_the_results_date(self):
        # Nabtesco 2026: last year's results came out on 2/12, a corrected copy on 9/30; the estimate stays in February.
        fy26 = (date(2026, 1, 1), date(2026, 12, 31))
        fy25 = (date(2025, 1, 1), date(2025, 12, 31))
        rows = [statement("a", date(2026, 2, 12), "FY", fy25, 900), statement("b", date(2026, 9, 30), "FY", fy25, 900),
                statement("c", date(2026, 11, 13), "3Q", fy26, 700)]
        self.assertEqual(next_earnings(rows, date(2026, 12, 25))["estimated_date"], date(2027, 2, 12))

    def test_dividend_dates_follow_t_plus_two_settlement(self):
        # Record date Monday 2025-03-31: last cum date 3/27, ex-date Friday 3/28.
        self.assertEqual(estimated_ex_date(date(2025, 3, 31)), date(2025, 3, 28))
        # Record date Sunday 2025-08-31 settles Friday 8/29, ex-date Thursday 8/28.
        self.assertEqual(estimated_ex_date(date(2025, 8, 31)), date(2025, 8, 28))
        sessions = [date(2025, 3, 26), date(2025, 3, 27), date(2025, 3, 28), date(2025, 3, 31),
                    date(2025, 4, 1)]
        self.assertEqual(ex_date_from_sessions(date(2025, 3, 31), sessions), date(2025, 3, 28))
        self.assertIsNone(ex_date_from_sessions(date(2025, 3, 31), sessions[:3]))
        upcoming = next_dividend(history(), date(2025, 9, 1), {date(2025, 1, 1): D(1)})
        self.assertEqual((upcoming["period"], upcoming["estimated_ex_date"],
                          upcoming["dividend_per_share_forecast"]), ("2Q", date(2025, 9, 29), D(10)))

    def test_exchange_calendar_moves_the_year_end_ex_date(self):
        # Record date Thursday 2026-12-31 is an exchange holiday: last settlement 12/30, so the ex-date is
        # Tuesday 12/29, not the weekday estimate 12/30.
        record = date(2026, 12, 31)
        sessions = [date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30), date(2027, 1, 4)]
        self.assertEqual(estimated_ex_date(record), date(2026, 12, 30))
        self.assertEqual(ex_date_for(record, sessions), (date(2026, 12, 29), "exchange_calendar"))
        # A calendar that ends before the record date falls back to the weekday estimate.
        self.assertEqual(ex_date_for(record, sessions[:3]), (date(2026, 12, 30), "weekday_estimate"))
        self.assertEqual(ex_date_for(record, None), (date(2026, 12, 30), "weekday_estimate"))

    def test_next_dividend_uses_the_calendar_when_given(self):
        on = date(2025, 9, 1)
        days = [on + timedelta(days=n) for n in range(1, 60) if (on + timedelta(days=n)).weekday() < 5]
        sessions = [d for d in days if d != date(2025, 9, 29)]  # pretend 9/29 is a holiday
        exact = next_dividend(history(), on, {date(2025, 1, 1): D(1)}, sessions)
        self.assertEqual((exact["estimated_ex_date"], exact["basis"]), (date(2025, 9, 26), "exchange_calendar"))
        self.assertEqual(exact["sessions_until_ex"], sum(on < d <= date(2025, 9, 26) for d in sessions))
        plain = next_dividend(history(), on, {date(2025, 1, 1): D(1)})
        self.assertEqual((plain["estimated_ex_date"], plain["basis"]), (date(2025, 9, 29), "weekday_estimate"))
        self.assertNotIn("sessions_until_ex", plain)

    def test_snapshot_ignores_disclosures_after_the_cutoff(self):
        rows = history()
        later = snapshot(rows, at(date(2025, 6, 1), 17), D(1000), date(2025, 6, 1), {})
        self.assertEqual(later["progress"]["status"], "full_year_reported")
        self.assertEqual(later["earnings"]["next_period_type"], "1Q")
        self.assertEqual(later["earnings"]["estimated_date"], date(2025, 8, 5))

    def test_total_return_and_account_receive_dividends_before_the_ex_date(self):
        sessions = [date(2025, 3, 26), date(2025, 3, 27), date(2025, 3, 28), date(2025, 3, 31),
                    date(2025, 4, 1)]
        bars = {day: Quote(D(100), D(100), D(100), D(100), D(1)) for day in sessions}
        bars[sessions[2]] = Quote(D(95), D(95), D(95), D(95), D(1))
        events, estimated = dividend_schedule(history()[1:2], sessions)
        self.assertEqual((events, estimated), ({date(2025, 3, 28): D(12)}, []))
        self.assertAlmostEqual(forward_return(sessions, bars, 0, 2, events), 0.07)
        self.assertAlmostEqual(forward_return(sessions, bars, 0, 2), -0.05)
        # Buying at the ex-date open does not receive the dividend.
        self.assertAlmostEqual(forward_return(sessions, bars, 1, 2, events), 100 / 95 - 1)
        account = Account(D(0), {"x": [[D(10), D(100)]]})
        account.execute({"x": D(0)}, {"x": bars}, sessions[2], D(0), {"x": D(1)}, "s", {"x": events})
        self.assertEqual(account.cash, D(10 * 12 + 10 * 95))
        self.assertEqual(account.income[0]["amount_yen"], D(120))

    def test_jquants_summary_fields_are_parsed(self):
        row = {"Code": "72030", "DiscNo": "9", "DiscDate": "2026-08-04", "DiscTime": "14:00:00",
               "DocType": "1QFinancialStatements_Consolidated_IFRS", "CurPerType": "1Q",
               "CurFYSt": "2026-04-01", "CurFYEn": "2027-03-31", "EPS": "120.69", "BPS": "",
               "ShEq": "37308828000000", "ShOutFY": "14594987460", "TrShFY": "2753153800",
               "FEPS": "272.17", "FDiv2Q": "50.0", "FDivFY": "50.0", "FDivAnn": "100.0", "Div2Q": ""}
        with patch.object(JQuantsMarketData, "_rows", return_value=iter([row])):
            item, = JQuantsMarketData("test").disclosures("72030")
        self.assertEqual((item.period_type, item.eps, item.bps), ("1Q", D("120.69"), None))
        self.assertEqual(item.shares_issued - item.treasury_shares, D(11841833660))
        metrics = {(f.metric, f.scope): f.amount for f in item.forecasts}
        self.assertEqual(metrics[("eps", "consolidated")], D("272.17"))
        self.assertEqual(metrics[("dividend_ann", "company")], D(100))
        self.assertEqual(item.dividends, ())


if __name__ == "__main__":
    unittest.main()
