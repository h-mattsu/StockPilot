"""plan-test-v1: the sale day, the ETF over the same sessions, and the verdicts fixed in the protocol."""

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from stockpilot import plan_test as pt
from stockpilot.exit_rules import FEE

FLAT = (100.0, 100.0)


def path(*days, length=pt.LAST + pt.WAIT + 1):
    """Session 0, then ``days``, then flat sessions at 100."""
    rows = [FLAT, *days]
    return rows + [FLAT] * (length - len(rows))


class ExitTests(unittest.TestCase):
    def test_the_sale_is_the_open_after_the_close_that_met_a_condition(self):
        self.assertEqual(pt.exit_of(path((100, 105), (105, 110), (111, 90))), (3, "open", "target"))
        self.assertEqual(pt.exit_of(path((100, 92))), (2, "open", "stop"))
        self.assertEqual(pt.exit_of(path((100, 92.01))), (21, "open", "time"))  # -7.99% is not a stop

    def test_the_condition_is_judged_through_the_20th_session(self):
        days = [FLAT] * 19 + [(100, 111), (112, 112)]
        self.assertEqual(pt.exit_of(path(*days)), (21, "open", "target"))
        self.assertEqual(pt.exit_of(path(*[FLAT] * 20, (100, 120))), (21, "open", "time"))

    def test_a_missing_open_waits_and_a_delisted_stock_is_cashed_at_its_last_close(self):
        self.assertEqual(pt.exit_of(path((100, 90), (None, None), None, (88, 89))), (4, "open", "stop"))
        gone = [FLAT, (100, 100), (100, 101)] + [None] * (pt.LAST + pt.WAIT - 2)
        self.assertEqual(pt.exit_of(gone), (2, "close", "delisted"))

    def test_no_trade_without_an_open_or_before_the_prices_reach_the_sale(self):
        self.assertIsNone(pt.exit_of(path((None, 100))))
        self.assertIsNone(pt.exit_of([FLAT, None]))
        self.assertIsNone(pt.exit_of([FLAT] * 10))


class OutcomeTests(unittest.TestCase):
    def test_the_etf_is_held_over_the_same_sessions_with_the_same_fees(self):
        stock = path((100, 111), (112, 112))
        bench = path((200, 201), (204, 300))
        paid = lambda a, b: 1.0 if a < 2 <= b else 0.0
        mine, etf = pt.outcome(stock, paid, bench, lambda a, b: 0.0, pt.exit_of(stock))
        self.assertAlmostEqual(mine, 100 * ((1 - FEE) * (1.12 * (1 - FEE) + 0.01) - 1))
        self.assertAlmostEqual(etf, 100 * ((1 - FEE) ** 2 * 1.02 - 1))


def rows(values, start=date(2017, 7, 3), selection=1.0):
    trade = dict(pct=1.0, etf_pct=0.5, reason="time", sold_session=21)
    return [dict(date=str(start + timedelta(days=7 * n)), picks=20, not_bought=0, plan_pct=v, excess_pt=v,
                 eligible_excess_pt=v - selection, selection_pt=selection, hold_excess_pt=v, trades=[trade])
            for n, v in enumerate(values)]


class VerdictTests(unittest.TestCase):
    def verdict(self, values, **kw):
        return pt.history_verdict(pt.summarize(rows(values, **kw), pt.BLOCK))

    def test_each_outcome(self):
        self.assertEqual(self.verdict([1.0, 0.8] * 125)["status"], "採用")
        self.assertEqual(self.verdict([0.3, 0.2] * 125)["status"], "差を確認できない")  # positive but too small
        self.assertEqual(self.verdict([-0.3, -0.2] * 125)["status"], "ETF に負ける")
        self.assertEqual(self.verdict([1.0] * 50)["status"], "評価不能")

    def test_a_gain_without_stock_selection_is_not_adopted(self):
        out = self.verdict([1.0, 0.8] * 125, selection=-0.1)
        self.assertFalse(out["adopted"])
        self.assertFalse(out["checks"]["selection_positive"])

    def test_forward_gives_no_verdict_before_the_end(self):
        summary = pt.summarize(rows([1.0] * 100), pt.FORWARD_BLOCK)
        self.assertIn("途中経過", pt.forward_verdict(summary, False))
        self.assertEqual(pt.forward_verdict(summary, True), "支持")


class JudgmentDateTests(unittest.TestCase):
    def test_every_5_sessions_with_the_last_exit_inside_the_period(self):
        sessions = [date(2022, 4, 1) + timedelta(days=n) for n in range(120)]
        found = pt.judgment_indices(sessions, first=date(2022, 4, 4))
        self.assertEqual(found[:2], [3, 8])
        self.assertLessEqual(sessions[found[-1] + pt.LAST], pt.LAST_EXIT)
        self.assertGreater(sessions[found[-1] + pt.STEP + pt.LAST], pt.LAST_EXIT)


class ForwardTests(unittest.TestCase):
    def test_a_day_whose_trades_may_still_be_open_is_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "ledger").mkdir()
            (base / "ledger" / "2026-12-14.json").write_text("{}")
            swing = base / "swing"
            (swing / "bars").mkdir(parents=True)
            (swing / "master").mkdir()
            sessions = [str(date(2026, 12, 14) + timedelta(days=n)) for n in range(pt.LAST)]  # one short
            (swing / "sessions.json").write_text(json.dumps(sessions))
            (swing / "topix.json").write_text("{}")
            for day in sessions:
                (swing / "bars" / f"{day}.json").write_text("{}")
            out = pt.forward(base / "ledger", base / "raw", swing, base / "fins")
            self.assertEqual(out["waiting"], ["2026-12-14"])
            self.assertEqual(out["summary"], dict(dates=0))
            self.assertIn("途中経過", out["status"])


if __name__ == "__main__":
    unittest.main()
