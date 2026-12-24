"""The ETF plan: recording a buy, the rounds left, this month's amounts and units, the page, the daily run."""

from datetime import date
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from stockpilot import etf_plan as ep

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import daily_record as dr  # noqa: E402

D = date.fromisoformat


def plan():
    return dict(total=2_000_000, months=["2026-12", "2027-01", "2027-02"], decided="2026-12-24", bought=[], funds=[
        dict(code="13060", name="TOPIX連動", short="TOPIX", weight=0.5),
        dict(code="14780", name="高配当", short="高配当", weight=0.2),
        dict(code="25590", name="全世界株式", short="全世界", weight=0.3)])


PRICES = {"13060": 409.5, "14780": 5654.0, "25590": 2830.0}


class Rounds(unittest.TestCase):
    def test_rounds_left(self):
        p = plan()
        self.assertEqual(ep.rounds_left(p, D("2026-11-30")), 3)
        self.assertEqual(ep.rounds_left(p, D("2026-12-24")), 3)
        self.assertEqual(ep.rounds_left(p, D("2027-01-05")), 2)
        self.assertEqual(ep.rounds_left(p, D("2027-02-27")), 1)
        self.assertEqual(ep.rounds_left(p, D("2027-04-01")), 1)

    def test_first_month_splits_each_target_in_three(self):
        rows = {r["fund"]["code"]: r for r in ep.rows(plan(), PRICES, D("2026-12-24"))}
        self.assertAlmostEqual(rows["13060"]["amount"], 1_000_000 / 3)
        self.assertEqual(rows["13060"]["buy"], 814)  # 333,333 / 409.5
        self.assertEqual(rows["14780"]["buy"], 23)  # 133,333 / 5,654
        self.assertEqual(rows["25590"]["buy"], 70)  # 200,000 / 2,830

    def test_done_this_month_then_the_rest_over_the_rounds_left(self):
        p = plan()
        ep.buy(p, "1306", D("2026-12-25"), 800, 410.0)
        rows = {r["fund"]["code"]: r for r in ep.rows(p, PRICES, D("2026-12-28"))}
        self.assertTrue(rows["13060"]["done"])
        self.assertEqual(rows["13060"]["buy"], 0)
        self.assertFalse(rows["14780"]["done"])
        rows = {r["fund"]["code"]: r for r in ep.rows(p, PRICES, D("2027-01-05"))}
        self.assertAlmostEqual(rows["13060"]["amount"], (1_000_000 - 328_000) / 2)
        self.assertEqual(rows["13060"]["value"], 800 * 409.5)


class Buy(unittest.TestCase):
    def test_only_funds_of_the_plan_and_positive(self):
        p = plan()
        self.assertEqual(ep.buy(p, "2559", D("2026-12-25"), 70, 2830)["code"], "25590")
        with self.assertRaises(ValueError):
            ep.buy(p, "7203", D("2026-12-25"), 1, 1.0)
        with self.assertRaises(ValueError):
            ep.buy(p, "1306", D("2026-12-25"), 0, 410.0)


class Page(unittest.TestCase):
    def test_page(self):
        p = plan()
        text = ep.page(p, PRICES, D("2026-12-24"), D("2026-12-23"))
        self.assertIn("2,000,000円を3回（12月・1月・2月）に分けて、TOPIX 50%・高配当 20%・全世界 30% で買う", text)
        self.assertIn("## 今月（1回目／3回）に買う分", text)
        self.assertIn("| TOPIX連動（1306） | 50% | 1,000,000円 | 0円 | 333,333円 | 409.5円 | 814口（333,333円） |", text)
        self.assertIn("| 1 | 2026年12月 | 今月 |", text)
        self.assertNotIn("## 持っている分", text)
        ep.buy(p, "1306", D("2026-12-25"), 800, 400.0)
        text = ep.page(p, PRICES, D("2026-12-28"), D("2026-12-28"))
        self.assertIn("| TOPIX連動（1306） | 50% | 1,000,000円 | 320,000円 | 今月分は済み | 409.5円 | — |", text)
        self.assertIn("| TOPIX連動（1306） | 800 | 400円 | 409.5円 | 327,600円 | +7,600円 | 100% |", text)
        self.assertIn("| 1 | 2026年12月 | 今月（一部済み） |", text)
        text = ep.page(p, PRICES, D("2027-01-05"), D("2027-01-05"))
        self.assertIn("## 今月（2回目／3回）に買う分", text)
        self.assertIn("| 1 | 2026年12月 | 済み |", text)

    def test_make_and_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            ep.save(path, plan())
            with mock.patch.object(ep, "last_prices", return_value=(PRICES, D("2026-12-23"))):
                out = ep.make(D("2026-12-24"), path, tmp)
            self.assertIn("814口", out.read_text(encoding="utf-8"))


class DailyRun(unittest.TestCase):
    def test_when_the_plan_and_the_tab_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            watch = repo / "data" / "watch"
            watch.mkdir(parents=True)
            with mock.patch.object(dr, "WATCH", watch), mock.patch.object(dr, "REPO", repo), \
                    mock.patch.object(dr, "cli") as cli:
                (watch / "doc.json").write_text('{"etf_node": "x"}')
                dr.check_etf_plan(D("2026-12-24"))
                cli.assert_not_called()
                ep.save(repo / "data" / "etf" / "plan.json", plan())
                dr.check_etf_plan(D("2026-12-24"))
                cli.assert_called_once_with("etf-plan", "report", "--date", "2026-12-24", "--publish")


if __name__ == "__main__":
    unittest.main()
