import io
import json
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from stockpilot import holdings as book
from stockpilot import watchlist as watch
from tests.test_holdings import BUY, DAY, NOW, Source, snap, tdnet_page

PLAN = dict(target_pct=10, stop_pct=-8, max_sessions=20)


def entry(buy, cancel=None, **kw):
    return watch.Entry("58570", date(2026, 12, 1), buy, cancel or dict(until=date(2027, 1, 31)), PLAN,
                       "ARE HD", **kw)


def bars(closes, day=DAY):
    """Daily bars ending on ``day``, one per calendar day (enough for averages)."""
    start = day - timedelta(days=len(closes) - 1)
    return [(start + timedelta(days=k), c, c) for k, c in enumerate(closes)]


class EvaluateTest(TestCase):
    def test_conditions_on_the_close(self):
        row = watch.evaluate(entry(dict(at_or_below=3500, above_sma=5)), DAY, bars([3600] * 4 + [3400] * 1),
                             slots_free=1, held_codes=set())
        # 5-day average 3560: the close 3400 is under it, so only the price condition holds.
        self.assertEqual([c["met"] for c in row["conditions"]], [True, False])
        self.assertEqual(row["conditions"][1]["level"], 3560.0)
        self.assertEqual(row["status"], "wait")

    def test_all_met_needs_a_free_slot(self):
        e = entry(dict(at_or_above=3500, not_before=date(2026, 12, 11)))
        self.assertEqual(watch.evaluate(e, DAY, bars([3500]), 1, set())["status"], "buy")
        self.assertEqual(watch.evaluate(e, DAY, bars([3500]), 0, set())["status"], "buy_no_slot")
        self.assertEqual(watch.evaluate(e, DAY - timedelta(days=1), bars([3500], DAY - timedelta(days=1)),
                                        1, set())["status"], "wait")
        self.assertEqual(watch.evaluate(e, DAY, bars([3500]), 1, {"58570"})["status"], "held")

    def test_the_reasons_to_stop_are_shown_before_buying(self):
        row = watch.evaluate(entry(dict(at_or_above=3500), breaks=["下方修正"]), DAY, bars([3500]), 1, set())
        section = dict(rules=dict(max_names=5, max_shares=100), held_names=1, slots_free=4, entries=[row], note="")
        self.assertIn("  - やめる理由：下方修正（買う前に必ず確かめる。自動では判定しない）", watch.lines(section))
        self.assertIn("先に「下方修正」が起きていないか確かめる",
                      book.action_lines(dict(positions=[], watchlist=section))[0])

    def test_a_plan_without_a_take_profit_is_shown(self):
        e = entry(dict(at_or_above=3500))
        e.plan = dict(stop_pct=-3.0, max_sessions=20, set_on="2026-12-14")
        row = watch.evaluate(e, DAY, bars([3500]), 1, set(), max_shares=100)
        section = dict(rules=dict(max_names=5, max_shares=100), held_names=1, slots_free=4, entries=[row], note="")
        self.assertTrue(any("買った後 利益確定なし／-3.0%／20営業日" in line for line in watch.lines(section)))

    def test_cancel_and_missing_data(self):
        e = entry(dict(above_sma=25), dict(below=3000, until=date(2026, 12, 10)))
        row = watch.evaluate(e, DAY, bars([2900] * 30), 1, set())
        self.assertEqual(row["status"], "cancel")
        self.assertEqual(len(row["cancel"]), 2)
        self.assertEqual(watch.evaluate(entry(dict(above_sma=25)), DAY, bars([3000] * 10), 1, set())["status"],
                         "data_short")
        self.assertEqual(watch.evaluate(entry(dict(above_sma=25)), DAY, bars([3000] * 10, DAY - timedelta(days=1)),
                                        1, set())["status"], "price_missing")

    def test_size_from_the_loss_at_the_stop_and_earnings_in_the_plan(self):
        no_lot = entry(dict(at_or_below=4000), max_loss_yen=1)
        self.assertEqual(watch.evaluate(no_lot, DAY, bars([3500]), 1, set())["size"]["shares"], 0)
        e = entry(dict(at_or_below=4000), max_loss_yen=4000)
        row = watch.evaluate(e, DAY, bars([3500]), 1, set(), dict(estimated_date=date(2027, 1, 5)))
        # 4,000 / (3,500 x 8%) = 14.3 -> 14 shares.
        self.assertEqual(row["size"], dict(shares=14, yen=49000, loss_at_stop_yen=3920, capped=False))
        self.assertTrue(row["earnings_in_plan"])
        later = watch.evaluate(e, DAY, bars([3500]), 1, set(), dict(estimated_date=date(2027, 2, 10)))
        self.assertFalse(later["earnings_in_plan"])
        # Held for months on purpose: the results date stays on show but does not hold the stock back.
        through = watch.Entry("58570", date(2026, 12, 1), dict(at_or_below=4000), dict(until=date(2027, 1, 31)),
                              dict(PLAN, through_earnings=True), "ARE HD")
        row = watch.evaluate(through, DAY, bars([3500]), 1, set(), dict(estimated_date=date(2027, 1, 5)))
        self.assertEqual((row["earnings_in_plan"], row["earnings_through"]), (False, True))

    def test_share_cap(self):
        row = watch.evaluate(entry(dict(at_or_below=4000)), DAY, bars([3500]), 1, set(), max_shares=100)
        self.assertEqual(row["size"], dict(shares=100, yen=350000, loss_at_stop_yen=28000, capped=True))
        # The accepted loss gives fewer shares than the cap: the loss decides.
        row = watch.evaluate(entry(dict(at_or_below=4000), max_loss_yen=4000), DAY, bars([3500]), 1, set(),
                             max_shares=100)
        self.assertEqual(row["size"]["shares"], 14)
        self.assertFalse(row["size"]["capped"])
        self.assertNotIn("size", watch.evaluate(entry(dict(at_or_below=4000)), DAY, bars([3500]), 1, set()))

    def test_yen_cap_marks_but_does_not_cut_the_shares(self):
        row = watch.evaluate(entry(dict(at_or_below=4000)), DAY, bars([3500]), 1, set(), max_shares=100,
                             max_yen=300_000)
        self.assertEqual(row["size"], dict(shares=100, yen=350000, loss_at_stop_yen=28000, capped=True,
                                           over_yen=True))
        section = dict(rules=dict(max_names=5, max_shares=100, max_yen=300_000), held_names=1, slots_free=4,
                       entries=[row], note="")
        self.assertIn("1銘柄の上限（約300,000円）を超えるので買わない", "\n".join(watch.lines(section)))
        row = watch.evaluate(entry(dict(at_or_below=4000)), DAY, bars([2500]), 1, set(), max_shares=100,
                             max_yen=300_000)
        self.assertFalse(row["size"]["over_yen"])
        section["entries"] = [row]
        self.assertNotIn("上限（約", "\n".join(watch.lines(section)))

    def test_rules_are_checked(self):
        folder = Path(tempfile.mkdtemp())
        for bad in (dict(max_yen=0), dict(max_yen="30万"), dict(min_cash_pct=100), dict(min_cash_pct=-1)):
            path = folder / "w.json"
            path.write_text(json.dumps(dict(rules=bad, entries=[])), encoding="utf-8")
            with self.assertRaises(ValueError):
                watch.load(path)
        path.write_text(json.dumps(dict(rules=dict(max_names=8, max_yen=300_000, min_cash_pct=20), entries=[])),
                        encoding="utf-8")
        self.assertEqual(watch.load(path)[0]["max_yen"], 300_000)

    def test_limit_take_profit_in_the_plan(self):
        plan = dict(PLAN, target_pct=5, target_limit=True)
        _, _, cleaned = watch.check_terms("80200", dict(above_sma=20), dict(until=DAY), plan, None)
        self.assertTrue(cleaned["target_limit"])
        with self.assertRaises(ValueError):
            watch.check_terms("80200", dict(above_sma=20), dict(until=DAY),
                              {k: v for k, v in plan.items() if k != "target_pct"}, None)
        e = watch.Entry("58570", date(2026, 12, 1), dict(at_or_below=4000), dict(until=date(2027, 1, 31)), plan, "ARE HD")
        row = watch.evaluate(e, DAY, bars([3500]), 1, set(), max_shares=100)
        section = dict(rules=dict(max_names=5, max_shares=100), held_names=0, slots_free=5, entries=[row], note="")
        self.assertIn("買った後 +5%（指値）", "\n".join(watch.lines(section)))

    def test_terms_are_checked(self):
        with self.assertRaises(ValueError):  # no price or average condition
            watch.check_terms("58570", dict(not_before=DAY), dict(until=DAY), PLAN, None)
        with self.assertRaises(ValueError):  # no last day
            watch.check_terms("58570", dict(at_or_below=1), {}, PLAN, None)
        self.assertEqual(watch.check_terms("13060", dict(below_sma=20), dict(until=DAY),
                                           dict(stop_pct=-3, max_sessions=20), None)[2],
                         dict(stop_pct=-3, max_sessions=20))  # no take-profit: the deadline sells
        self.assertTrue(watch.check_terms("13060", dict(below_sma=20), dict(until=DAY),
                                          dict(stop_pct=-8, max_sessions=60, through_earnings=True), None)[2]["through_earnings"])
        with self.assertRaises(ValueError):
            watch.check_terms("13060", dict(below_sma=20), dict(until=DAY),
                              dict(stop_pct=-8, max_sessions=60, through_earnings="yes"), None)
        with self.assertRaises(ValueError):  # no exit plan
            watch.check_terms("58570", dict(at_or_below=1), dict(until=DAY), dict(target_pct=10), None)
        with self.assertRaises(ValueError):
            watch.check_terms("58570", dict(above_sma=1), dict(until=DAY), PLAN, None)


class CliTest(TestCase):
    def main(self, *args):
        from stockpilot.__main__ import main as cli
        with patch("sys.argv", ["stockpilot", *args]):
            return cli()

    def test_add_remove_show(self):
        path = str(Path(tempfile.mkdtemp()) / "w.json")
        add = ["watchlist", "add", "--file", path, "--code", "5857", "--name", "ARE HD", "--date", "2026-12-10",
               "--reason", "進捗が前年より良い", "--break", "下方修正", "--above-sma", "20", "--cancel-below", "3000",
               "--until", "2027-01-29", "--max-loss-yen", "4000",
               "--target-pct", "10", "--stop-pct", "-8", "--max-sessions", "20"]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(self.main(*add), 0)
            with self.assertRaises(SystemExit):  # already watched
                self.main(*add)
            with self.assertRaises(SystemExit):  # no plan
                self.main("watchlist", "add", "--file", path, "--code", "4202", "--above-sma", "20",
                          "--until", "2027-01-29")
            no_target = ["watchlist", "add", "--file", path, "--code", "1306", "--below-sma", "20",
                         "--until", "2027-03-31", "--stop-pct", "-3", "--max-sessions", "20"]
            with self.assertRaises(SystemExit):  # leaving out the take-profit must be said
                self.main(*no_target)
            with self.assertRaises(SystemExit):  # not both
                self.main(*no_target, "--no-target", "--target-pct", "2")
            self.assertEqual(self.main(*no_target, "--no-target"), 0)
            with self.assertRaises(SystemExit):  # a reason is needed to stop watching
                self.main("watchlist", "remove", "--file", path, "--code", "5857")
            self.assertEqual(self.main("watchlist", "remove", "--file", path, "--code", "5857", "--date",
                                       "2026-12-20", "--reason", "下方修正"), 0)
        _, entries = watch.load(path)
        self.assertEqual(entries[0].buy, dict(above_sma=20))
        self.assertEqual(entries[0].cancel, dict(below=3000.0, until=date(2027, 1, 29)))
        self.assertEqual((entries[0].removed_on, entries[0].removed_reason), (date(2026, 12, 20), "下方修正"))
        self.assertEqual(entries[1].plan, dict(stop_pct=-3.0, max_sessions=20, set_on=str(entries[1].added_on)))
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(saved["entries"][0]["plan"]["set_on"], "2026-12-10")


class WithHoldingsTest(TestCase):
    def test_holdings_check_reports_the_watchlist(self):
        folder = Path(tempfile.mkdtemp())
        book.save(folder / "h.json", dict(book.DEFAULT_RULES),
                  [book.Position("19610", 20, BUY, plan=PLAN), book.Position("81540", 10, BUY, plan=PLAN)])
        watch.save(folder / "w.json", dict(watch.DEFAULT_RULES, max_names=2),
                   [entry(dict(at_or_above=3000), max_loss_yen=4000),
                    watch.Entry("42020", date(2026, 12, 1), dict(at_or_below=1000), dict(until=DAY), PLAN, "ダイセル",
                                removed_on=date(2026, 12, 5), removed_reason="やめた")])
        prices = {BUY: {"19610": snap(2500), "81540": snap(5000), "13060": snap(3000)},
                  DAY: {"19610": snap(2550), "81540": snap(5100), "13060": snap(3030)}}

        class WithBars(Source):
            def records(self, path, params):
                self.asked = params
                return [dict(Date=str(d), C=c, AdjC=c) for d, c, _ in bars([3100] * 3)]

        source = WithBars(prices)
        report = book.check(source, folder / "h.json", folder / "r", DAY, NOW, tdnet_page(
            [("20261211", "15:30", "58570", "140120261211000001", "業績予想の修正に関するお知らせ")]),
            earnings_for=lambda code: None, market_for=lambda: (None, []), watchlist_path=folder / "w.json")
        section = report["watchlist"]
        self.assertEqual((section["held_names"], section["slots_free"]), (2, 0))
        self.assertEqual([r["code"] for r in section["entries"]], ["58570"])  # the removed entry is left out
        row = section["entries"][0]
        self.assertEqual(row["status"], "buy_no_slot")

        self.assertEqual(row["disclosures"][0]["title"], "業績予想の修正に関するお知らせ")
        self.assertEqual(source.asked["code"], "58570")
        text = (folder / "r" / f"{DAY}.md").read_text(encoding="utf-8")
        self.assertIn("## 監視リスト（保有 2銘柄／上限 2、空き 0）", text)
        self.assertIn("終値の条件を満たしたが、保有の枠が空いていないので買わない", text)
        self.assertIn("ARE HD（5857）：終値 3,100円", text)
        self.assertIn("買うなら 16株・約49,600円（損切りで約3,968円の損失）", text)

    def test_no_cap_on_names(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "w.json").write_text(json.dumps(dict(rules=dict(max_names=None), entries=[])), encoding="utf-8")
        rules, _ = watch.load(folder / "w.json")
        self.assertIsNone(rules["max_names"])
        (folder / "w.json").write_text(json.dumps(dict(rules=dict(max_names=0), entries=[])), encoding="utf-8")
        with self.assertRaises(ValueError):
            watch.load(folder / "w.json")
        section = dict(rules=dict(max_names=None, max_shares=100), held_names=7, slots_free=None, entries=[], note="")
        self.assertIn("保有 7銘柄／上限なし", "\n".join(watch.lines(section)))
