import io
import json
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from stockpilot import account_book as acct
from stockpilot import buy_check
from stockpilot import etf
from stockpilot import holdings as book

D0, F1, D1, D2 = date(2027, 1, 4), date(2027, 1, 15), date(2027, 1, 29), date(2027, 2, 26)
SESSIONS = [D0 + timedelta(days=k) for k in range(60) if (D0 + timedelta(days=k)).weekday() < 5]
CLOSES = {D0: Decimal(100), F1: Decimal(110), D1: Decimal(121), D2: Decimal("108.9")}


def entry(day, total, cash):
    return acct.Entry(day, Decimal(total), Decimal(cash))


class ReportTest(TestCase):
    def run_report(self, flows, distributions=()):
        entries = [entry(D0, 1_000_000, 500_000), entry(D1, 1_250_000, 250_000), entry(D2, 1_000_000, 400_000)]
        return acct.report(entries, flows, SESSIONS, CLOSES.__getitem__, list(distributions))

    def test_deposit_is_not_a_gain_and_buys_the_etf(self):
        out = self.run_report([acct.Flow(F1, Decimal(110_000))])
        first, second = out["periods"]
        # Modified Dietz: 140,000 gained on 1,000,000 + 110,000 × 14/25 days.
        self.assertEqual(first["return_pct"], 13.19)
        # ETF: 10,000 units, then 1,000 more at 110; 11,000 × 121.
        self.assertEqual(first["etf_account_yen"], 1_331_000)
        self.assertEqual(first["etf_return_pct"], 20.82)
        self.assertEqual(first["difference_yen"], -81_000)
        self.assertEqual(first["flows_yen"], 110_000)
        self.assertEqual(first["cash_share_pct"], 20.0)
        self.assertEqual((second["return_pct"], second["etf_return_pct"], second["excess_pt"]), (-20.0, -10.0, -10.0))
        self.assertEqual(second["etf_account_yen"], 1_197_900)
        self.assertEqual(second["drawdown_pct"], -20.0)
        self.assertEqual((out["cumulative_pct"], out["etf_cumulative_pct"]), (-9.45, 8.74))
        self.assertEqual((first["gain_yen"], first["etf_gain_yen"], second["gain_yen"]), (140_000, 221_000, -250_000))
        self.assertEqual((out["gain_yen"], out["etf_gain_yen"]), (-110_000, 87_900))
        self.assertEqual((out["worst_drawdown_pct"], out["months"], out["months_up"], out["months_beat_etf"],
                          out["months_at_goal"], out["mean_month_pct"]), (-20.0, 2, 1, 0, 1, -3.41))
        self.assertEqual(out["deposits_yen"], 110_000)
        self.assertIn("口座 1,000,000円", "\n".join(acct.lines(out)))

    def test_flows_outside_the_records_are_reported_not_counted(self):
        out = self.run_report([acct.Flow(D0, Decimal(5)), acct.Flow(D2 + timedelta(days=3), Decimal(7))])
        self.assertEqual(out["periods"][0]["flows_yen"], 0)
        self.assertEqual(len(out["missing"]), 2)

    def test_distributions_are_cash_in_the_etf_account(self):
        record = date(2027, 2, 10)
        ex = next(iter(etf.ex_dates([(record, Decimal(2))], SESSIONS)))
        self.assertTrue(D1 < ex <= D2)
        out = self.run_report([acct.Flow(F1, Decimal(110_000))], [(record, Decimal(2))])
        self.assertEqual(out["periods"][1]["etf_account_yen"], 1_197_900 + 11_000 * 2)

    def test_withdrawal_larger_than_the_etf_account_is_refused(self):
        with self.assertRaises(ValueError):
            self.run_report([acct.Flow(F1, Decimal(-2_000_000))])

    def test_one_record_has_no_periods(self):
        out = acct.report([entry(D0, 1, 0)], [], SESSIONS, CLOSES.__getitem__, [])
        self.assertEqual(out["periods"], [])
        self.assertIn("2回目の記録", "\n".join(acct.lines(out)))

    def test_entries_are_checked(self):
        with self.assertRaises(ValueError):
            acct.record([], entry(D0, 100, 200))
        with self.assertRaises(ValueError):
            acct.add_flow([], acct.Flow(D0, Decimal(0)))
        # A second record of the same day replaces the first.
        kept = acct.record([entry(D0, 100, 0)], entry(D0, 120, 10))
        self.assertEqual([e.total_yen for e in kept], [120])


def held(code, value, shares=10):
    return dict(code=code, name=None, shares=shares, value_yen=value)


class HolidayTest(TestCase):
    FRI, SUN, MON, TUE = date(2027, 1, 8), date(2027, 1, 10), date(2027, 1, 11), date(2027, 1, 12)
    THU = date(2027, 1, 7)
    SESSIONS = [THU, FRI, MON, TUE]
    CLOSES = {THU: Decimal(100), FRI: Decimal(100), MON: Decimal(110), TUE: Decimal(110)}

    def test_a_weekend_deposit_buys_at_the_next_close_not_the_friday_close(self):
        entries = [entry(self.THU, 1000, 0), entry(self.SUN, 2000, 1000), entry(self.TUE, 2100, 0)]
        out = acct.report(entries, [acct.Flow(self.SUN, Decimal(1000))], self.SESSIONS, self.CLOSES.__getitem__, [])
        # On Sunday the deposit is still cash; it buys at Monday's 110, so on Tuesday 10 × 110 + 1,000 = 2,100.
        self.assertEqual([p["etf_account_yen"] for p in out["periods"]], [2000, 2100])
        self.assertEqual(out["periods"][1]["difference_yen"], 0)

    def test_deposit_after_the_last_session_stays_cash(self):
        entries = [entry(self.THU, 1000, 0), entry(self.SUN, 2000, 1000)]
        out = acct.report(entries, [acct.Flow(self.SUN, Decimal(1000))], self.SESSIONS[:2], self.CLOSES.__getitem__, [])
        self.assertEqual(out["periods"][0]["etf_account_yen"], 2000)
        self.assertTrue(any("現金のまま" in m for m in out["missing"]))

    def test_first_record_on_a_holiday_uses_the_previous_close(self):
        entries = [entry(date(2027, 1, 9), 1000, 0), entry(self.TUE, 1100, 0)]
        out = acct.report(entries, [], self.SESSIONS, self.CLOSES.__getitem__, [])
        self.assertEqual(out["periods"][0]["etf_return_pct"], 10.0)

    def test_a_withdrawal_is_paid_from_cash_first(self):
        closes = {d: Decimal(100) for d in self.SESSIONS}
        entries = [entry(self.THU, 1000, 0), entry(self.TUE, 50, 50)]
        # Record date Monday: the ex-date is Friday, so the 10 units are paid 100 yen in cash.
        out = acct.report(entries, [acct.Flow(self.MON, Decimal(-1050))], self.SESSIONS, closes.__getitem__,
                          [(self.MON, Decimal(10))])
        self.assertEqual(out["periods"][0]["etf_account_yen"], 50)

    def test_the_goal_is_judged_before_rounding(self):
        entries = [entry(D0, 1_000_000, 0), entry(D1, 1_014_960, 0)]
        out = acct.report(entries, [], SESSIONS, CLOSES.__getitem__, [])
        self.assertEqual(out["periods"][0]["return_pct"], 1.5)  # shown rounded
        self.assertEqual(out["months_at_goal"], 0)  # +1.496% is below +1.5%

    def test_a_skipped_month_is_not_a_month(self):
        entries = [entry(D0, 1000, 0), entry(D2, 1100, 0)]
        out = acct.report(entries, [], SESSIONS, CLOSES.__getitem__, [])
        self.assertEqual((out["periods"][0]["monthly"], out["months"], out["mean_month_pct"]), (False, 0, None))
        self.assertTrue(any("1か月とみなせない" in m for m in out["missing"]))


class BuyCheckTest(TestCase):
    RULES = dict(max_names=5, max_shares=100)

    def test_loss_limit_still_applies_without_a_share_cap(self):
        out = buy_check.check("58570", "ARE HD", 100, Decimal(3400), Decimal(800_000), [], -3.0,
                              dict(self.RULES, max_shares=None), "buy", max_loss_yen=1000)
        self.assertTrue(any("許容損失額" in w for w in out["warnings"]))

    def test_stop_order_uses_the_page_tick_before_comparing_the_loss_cap(self):
        out = buy_check.check("84100", None, 100, Decimal(331), Decimal(800_000), [], -3.0,
                              self.RULES, "buy", max_loss_yen=995, stop_order=True)
        self.assertEqual(out["losses"][0]["yen"], -1000)
        text = "\n".join(buy_check.lines(out, None, []))
        self.assertIn("許容損失額", text)
        self.assertIn("逆指値 321円", text)
        self.assertNotIn("引けで判定", text)

    def test_numbers(self):
        out = buy_check.check("58570", "ARE HD", 30, Decimal(3400), Decimal(400_000),
                              [held("40440", 300_000), held("19610", 100_000)], -8.0, self.RULES, "buy")
        self.assertEqual((out["cost_yen"], out["cash_after_yen"], out["account_yen"]), (102_000, 298_000, 800_000))
        self.assertEqual((out["this_stock_pct"], out["stocks_after_pct"]), (12.8, 62.8))
        self.assertEqual(out["largest"], dict(code="40440", name="40440", yen=300_000, pct=37.5))
        self.assertEqual([(x["pct"], x["yen"]) for x in out["losses"]],
                         [(-8.0, -8160), (-10, -10_200), (-20, -20_400), (-33, -33_660)])
        self.assertEqual(out["common_drop"]["yen"], -50_200)
        # The stock already held above 30% is pointed out even though another stock is bought.
        self.assertEqual(len(out["warnings"]), 1)
        self.assertIn("保有中の40440（4044）が口座の 37.5%", out["warnings"][0])

    def test_warnings(self):
        out = buy_check.check("72030", None, 100, Decimal(3000), Decimal(200_000), [held("72030", 30_000, shares=10)],
                              -8.0, self.RULES, None)
        text = "\n".join(out["warnings"])
        self.assertIn("100,000円 足りない", text)
        self.assertIn("110株", text)
        self.assertIn("監視リストにない", text)
        self.assertIn("口座の", text)
        out = buy_check.check("58570", None, 1, Decimal(10), Decimal(1000), [held(str(k), 1) for k in range(5)],
                              -8.0, self.RULES, "wait")
        self.assertIn("6銘柄", "\n".join(out["warnings"]))
        self.assertIn("wait", "\n".join(out["warnings"]))

    def test_yen_cap_and_cash_to_keep(self):
        rules = dict(self.RULES, max_yen=300_000, min_cash_pct=20)
        out = buy_check.check("58570", None, 100, Decimal(3400), Decimal(400_000), [held("40440", 300_000)], -5.0,
                              rules, "buy")
        text = "\n".join(out["warnings"])
        self.assertIn("340,000円になり、1銘柄の上限 300,000円を超える", text)
        # Cash after: 60,000 of 700,000 = 8.6%.
        self.assertIn("口座の 8.6% で、残すと決めた 20% を下回る", text)
        out = buy_check.check("58570", None, 50, Decimal(3400), Decimal(400_000), [held("40440", 100_000)], -5.0,
                              rules, "buy")
        self.assertFalse([w for w in out["warnings"] if "1銘柄の上限" in w or "残すと決めた" in w])

    def test_a_holding_without_a_value_still_counts(self):
        rows = [held("72030", None, shares=80), held("40440", 100_000)]
        out = buy_check.check("72030", None, 30, Decimal(1000), Decimal(100_000), rows, -8.0, self.RULES, "held")
        self.assertEqual((out["shares_after"], out["names_after"], out["partial"]), (110, 2, ["72030"]))
        text = "\n".join(out["warnings"])
        self.assertIn("110株", text)
        self.assertIn("判明分だけ", text)
        self.assertIn("判明分のみ", "\n".join(buy_check.lines(out, "2026-12-11", [])))

    def test_a_wider_stop_drops_the_smaller_gaps(self):
        out = buy_check.check("58570", None, 1, Decimal(100), Decimal(100), [], -15.0, self.RULES, "buy")
        self.assertEqual([x["pct"] for x in out["losses"]], [-15.0, -20, -33])

    def test_values_come_from_the_newest_check(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "2026-12-10.json").write_text(json.dumps(dict(date="2026-12-10", positions=[])))
        (folder / "2026-12-11.json").write_text(json.dumps(dict(date="2026-12-11", positions=[
            dict(code="40440", bought_on="2026-12-10", shares=21, value_yen=101_850.0)])))
        positions = [book.Position("40440", 21, date(2026, 12, 10), Decimal(4910)),
                     book.Position("19610", 40, date(2026, 12, 14), Decimal(2600)),
                     book.Position("81540", 20, date(2026, 12, 14))]
        rows, day, missing = buy_check.latest_values(folder, positions)
        self.assertEqual(day, "2026-12-11")
        self.assertEqual([r["value_yen"] for r in rows], [101_850.0, 104_000.0, None])
        self.assertEqual(len(missing), 2)


class CliTest(TestCase):
    def main(self, *args):
        from stockpilot.__main__ import main as cli
        out = io.StringIO()
        with patch("sys.argv", ["stockpilot", *args]), redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli()
        return code, out.getvalue()

    def test_account_record_flow_show(self):
        path = str(Path(tempfile.mkdtemp()) / "account.json")
        self.assertEqual(self.main("account", "record", "--file", path, "--date", "2026-12-30", "--total", "1000000",
                                   "--cash", "300000")[0], 0)
        self.main("account", "flow", "--file", path, "--date", "2027-01-10", "--yen", "-50000", "--note", "生活費")
        code, out = self.main("account", "show", "--file", path)
        saved = json.loads(out)
        self.assertEqual(saved["entries"], [dict(date="2026-12-30", total_yen=1_000_000, cash_yen=300_000)])
        self.assertEqual(saved["flows"], [dict(date="2027-01-10", yen=-50_000, note="生活費")])

    def test_precheck(self):
        folder = Path(tempfile.mkdtemp())
        holdings = folder / "h.json"
        book.save(holdings, dict(book.DEFAULT_RULES), [])
        code, out = self.main("holdings", "precheck", "--file", str(holdings), "--reports", str(folder / "r"),
                              "--watchlist", str(folder / "none.json"), "--code", "5857", "--shares", "10",
                              "--price", "3400", "--cash", "100000")
        self.assertEqual(code, 0)
        self.assertIn("買う額 34,000円。残る現金 66,000円", out)
        self.assertIn("監視リストにない", out)
