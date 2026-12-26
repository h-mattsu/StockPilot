"""The tab of the stocks to buy at the close by the user's way: the past gap-ups, the sorting, the page, the daily run."""

from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from stockpilot import close_picks as cp
from stockpilot import watch_publish as wp
from stockpilot.market import JAPAN

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import daily_record as dr  # noqa: E402

TODAY = date(2026, 12, 24)
NOW = datetime.combine(TODAY, time(14, 45), JAPAN.timezone)


def row(code, name, **kw):
    return dict(dict(code=code, name=name, status="buy", candidate=True, cancel=False, waiting=None,
                     earnings_in_plan=False, verdict="終値条件を満たした", max_yen=500000, next_earnings=None), **kw)


def q(price, previous=100.0):
    return dict(price=price, previous=previous, at=NOW - timedelta(minutes=20))


PAST = {"1": dict(rate=0.5, median_gap=0.005, range=0.02), "2": dict(rate=0.6, median_gap=0.004, range=0.02),
        "3": dict(rate=0.7, median_gap=0.006, range=0.05), "4": dict(rate=0.5, median_gap=0.005, range=0.02)}


class History(unittest.TestCase):
    def test_share_median_and_range_of_the_sessions_before(self):
        days = [TODAY - timedelta(days=k) for k in range(90, 0, -1)]
        # closes 100, opens alternating 101 (up 1%) and 99 (down 1%); high 102, low 98
        bars = [{"1": [101.0 if k % 2 else 99.0, 102.0, 98.0, 100.0]} for k in range(len(days))]
        with mock.patch("stockpilot.swing_data.load", return_value=(days, lambda: iter(zip(days, bars)), {}, {})):
            past = cp.history("x", ["1", "2"], TODAY)
        self.assertNotIn("2", past)
        self.assertAlmostEqual(past["1"]["rate"], 0.5)
        self.assertAlmostEqual(past["1"]["median_gap"], 0.01)
        self.assertAlmostEqual(past["1"]["range"], 0.04)


class SortOut(unittest.TestCase):
    def test_the_users_way(self):
        rows = [row("1", "A"), row("2", "B"), row("3", "C"), row("4", "D"), row("5", "E", status="held")]
        quotes = {"1": q(99.0), "2": q(99.5), "3": q(99.0), "4": q(101.0), "5": q(99.0)}
        picks, others = cp.sort_out(rows, quotes, PAST, 0.002, TODAY)
        self.assertEqual([p[0]["name"] for p in picks], ["B", "A"])  # higher share of opens up first
        reasons = dict((r["name"], why) for r, why in others)
        self.assertTrue(reasons["C"].startswith("値動きが大きい"))
        self.assertTrue(reasons["D"].startswith("今日は上げ"))
        self.assertEqual(reasons["E"], "保有中")

    def test_no_pick_on_a_market_of_minus_one_percent(self):
        picks, others = cp.sort_out([row("1", "A")], {"1": q(99.0)}, PAST, -0.012, TODAY)
        self.assertEqual((picks, others[0][1]), ([], "相場が −1%以下の日"))

    def test_too_deep_a_fall_earnings_and_non_candidates(self):
        rows = [row("1", "A"), row("2", "B", next_earnings="2026-12-26"), row("4", "D", candidate=False)]
        quotes = {"1": q(97.5), "2": q(99.5), "4": q(99.5)}
        _, others = cp.sort_out(rows, quotes, PAST, 0.0, TODAY)
        reasons = dict((r["name"], why) for r, why in others)
        self.assertTrue(reasons["A"].startswith("下げすぎ"))
        self.assertEqual(reasons["B"], "決算 12/26")
        self.assertTrue(reasons["D"].startswith("夜のページで候補外"))
        # A stock held for months is bought from the main table, not at the close for a few sessions.
        _, others = cp.sort_out([row("1", "L", long=True)], {"1": q(99.5)}, PAST, 0.0, TODAY)
        self.assertEqual(others[0][1], "数か月持つ銘柄（本体の表で買う）")


class Page(unittest.TestCase):
    def test_prices_of_the_pick(self):
        text = cp.page(date(2026, 12, 23), [row("1", "A（1111）")], {"1": q(1000.0, 1005.0)},
                       q(3000.0, 2990.0), {"1": dict(rate=0.55, median_gap=0.005, range=0.02)}, NOW)
        self.assertIn("| A（1111） | 1,000<br>-0.5% | 55% | +0.5%：1,005円 | 970円 | 100,000円 |", text)
        self.assertIn("ほとんど当てない", text)

    def test_no_pick(self):
        text = cp.page(date(2026, 12, 23), [row("1", "A")], {"1": q(99.0)}, q(98.0, 100.0), PAST, NOW)
        self.assertIn("−1%以下なので、今日は選ばない", text)
        self.assertIn("当たる銘柄はありません", text)

    def test_make_writes_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "2026-12-23-limits.json").write_text(json.dumps(dict(day="2026-12-23", rows=[row("10010", "A")])))
            def body(url):  # the stock -1%, the market (1306) +0%
                meta = dict(regularMarketPrice=99.0, chartPreviousClose=99.0 if "1306" in url else 100.0,
                            regularMarketTime=int(NOW.timestamp()))
                return json.dumps(dict(chart=dict(result=[dict(meta=meta)]))).encode()

            with mock.patch.object(cp, "history", return_value={"10010": PAST["1"]}):
                path, read = cp.make(TODAY, NOW, tmp, body, reports_dir=tmp)
            self.assertEqual(read, 1)
            self.assertIn("| A | 99<br>-1.0% | 50% |", path.read_text(encoding="utf-8"))


class Publish(unittest.TestCase):
    def test_copied_into_its_own_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "data" / "watch"
            folder.mkdir(parents=True)
            (folder / "doc.json").write_text(json.dumps(dict(doc_id="d", node="main", close_node="tab4")))
            (folder / f"{TODAY}-close.md").write_text("| a | b |\n| --- | --- |\n| 1 | 2 |\n")
            runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="PUBLISHED rev=3", stderr=""))
            with mock.patch.object(wp, "claude_binary", return_value="claude"):
                self.assertTrue(wp.publish_close(tmp, TODAY, lambda m: None, runner))
            self.assertIn('"id": "tab4"', runner.call_args[0][0][2])


class DailyRun(unittest.TestCase):
    def test_runs_in_the_session_when_the_doc_has_the_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "doc.json"
            with mock.patch.object(dr, "WATCH", Path(tmp)), mock.patch.object(dr, "cli") as cli:
                config.write_text('{"live_node": "x"}')
                dr.close_picks_tab(NOW)
                cli.assert_not_called()
                config.write_text('{"close_node": "x"}')
                dr.close_picks_tab(NOW)
                cli.assert_called_once_with("close-picks", "--date", "2026-12-24", "--publish")

    def test_not_before_two_in_the_afternoon(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "doc.json").write_text('{"close_node": "x"}')
            day = date(2026, 12, 24)
            with mock.patch.object(dr, "WATCH", Path(tmp)), mock.patch.object(dr, "cli") as cli:
                dr.close_picks_tab(datetime.combine(day, time(13, 59), JAPAN.timezone))
                cli.assert_not_called()
                dr.close_picks_tab(datetime.combine(day, time(14, 0), JAPAN.timezone))
                cli.assert_called_once_with("close-picks", "--date", "2026-12-24", "--publish")


if __name__ == "__main__":
    unittest.main()
