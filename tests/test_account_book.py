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
        self.assertEqual((out["worst_drawdown_pct"], out["periods_up"], out["periods_beat_etf"]), (-20.0, 1, 0))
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


class BuyCheckTest(TestCase):
    RULES = dict(max_names=5, max_shares=100)

    def test_numbers(self):
        out = buy_check.check("58570", "ARE HD", 30, Decimal(3400), Decimal(400_000),
                              [held("40440", 300_000), held("19610", 100_000)], -8.0, self.RULES, "buy")
        self.assertEqual((out["cost_yen"], out["cash_after_yen"], out["account_yen"]), (102_000, 298_000, 800_000))
        self.assertEqual((out["this_stock_pct"], out["stocks_after_pct"], out["largest_pct"]), (12.8, 62.8, 37.5))
        self.assertEqual([(x["pct"], x["yen"]) for x in out["losses"]],
                         [(-8.0, -8160), (-10, -10_200), (-20, -20_400), (-33, -33_660)])
        self.assertEqual(out["common_drop"]["yen"], -50_200)
        self.assertEqual(out["warnings"], [])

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
        self.assertEqual([r["value_yen"] for r in rows], [101_850.0, 104_000.0])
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
