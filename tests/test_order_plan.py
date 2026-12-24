from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from stockpilot import order_plan as op
from stockpilot import watch_page as wp
from stockpilot.market import JAPAN

DAY, TARGET = date(2026, 12, 18), date(2026, 12, 21)
RULES = dict(max_names=5, max_shares=100, max_yen=300000, min_cash_pct=20, max_orders=10)
HELD = [("80200", 252150.0)]
# The candidates of the 12/21 page, in its order.
TOP = [("84250", 1353, 1312), ("79840", 874, 847), ("84100", 327, 317), ("27300", 2527, 2451), ("54060", 2000, 1940),
       ("97570", 2500, 2425)]


def at(*when):
    return datetime(*when, tzinfo=JAPAN.timezone)


NOW = at(2026, 12, 21, 8, 45)


def offer(code, limit, stop, until="3営業日目の引け"):
    return dict(code=code, name=code[:4], limit=limit, stop=stop, target=None, until=until)


def offers(rows=TOP):
    return [offer(*r) for r in rows]


def funds(yen, when=at(2026, 12, 21, 7, 30), basis="buying_power", open_buys=0, open_yen=None):
    return op.check_funds(when, yen, basis, open_buys, open_yen)


def resting(code, limit, when=datetime(2026, 12, 21, 7, 0), expires=TARGET, live=True):
    return dict(code=code, side="buy", live=live, expires=expires, at=when, limit_yen=limit, ordered=100, filled=0)


def make(yen=None, rows=TOP, held=HELD, buys=(), rules=RULES, **more):
    money = more.pop("funds", None if yen is None else funds(yen))
    return op.make(offers(rows), rules, held, list(buys), money, DAY, TARGET, more.pop("now", NOW), **more)


def codes(plan):
    return [o["code"] for o in plan["orders"]]


def why(plan):
    return {p["code"]: p["why"] for p in plan["passed"]}


class OrderPlanTest(TestCase):
    def test_four_slots_give_four_orders_with_their_whole_burden(self):
        plan = make(1_000_000)
        self.assertEqual((plan["status"], plan["slots"], plan["yen"], plan["loss"], plan["names_after"], plan["cash_after"]),
                         ("ready", 4, 508_100, 15_400, 5, 491_900))
        self.assertAlmostEqual(plan["cash_after_pct"], 100 * 491_900 / 1_252_150)
        self.assertEqual(set(why(plan).values()), {"保有の枠がない"})
        text = "\n".join(op.lines(plan, "12/21（月）", "12/23（水）の引け"))
        for part in ("今日出せる新しい買い注文：4銘柄", "508,100円", "15,400円", "最大損失ではなく", "保有 5銘柄（今1＋新規4、上限5）",
                     "491,900円（39%）"):
            self.assertIn(part, text)
        self.assertNotIn("|", text)  # a list: no sideways scrolling on the phone

    def test_unknown_money_is_not_zero_and_not_orderable(self):
        plan = make()
        self.assertEqual((plan["status"], plan["cash_after"], len(plan["orders"])), ("unconfirmed", None, 4))
        # 232,163 yen keeps 20% after the first order: (x - 135,300) / (x + 252,150) = 0.2
        self.assertEqual(plan["needs"], [233_000, 342_000, 383_000, 699_000])
        text = "\n".join(op.lines(plan, "12/21（月）", "x"))
        self.assertIn("発注可能額は未確認", text)
        self.assertIn("残る現金 未確認", text)
        self.assertNotIn("今日出せる", text)
        zero = make(0)  # known to be zero
        self.assertEqual((zero["status"], zero["orders"]), ("short", []))

    def test_old_and_future_records_do_not_count(self):
        for when, good in ((at(2026, 12, 18, 15, 0), False), (at(2026, 12, 18, 15, 30), True), (at(2026, 12, 20, 22, 0), True),
                           (at(2026, 12, 21, 8, 46), False)):
            self.assertEqual(make(funds=funds(10 ** 6, when))["status"], "ready" if good else "unconfirmed", when)

    def test_cash_share_is_kept_when_everything_fills(self):
        plan = make(600_000)  # the account is 852,150: at least 170,430 must stay
        self.assertEqual(codes(plan), ["84250", "79840", "84100"])
        self.assertEqual(why(plan)["27300"], "約定後の現金が20%を割る")
        self.assertGreaterEqual(plan["cash_after_pct"], 20)
        self.assertEqual(why(make(100_000))["84250"], "買付余力が足りない")

    def test_resting_orders_take_slots_and_are_not_subtracted_twice(self):
        # The broker already took 200,000 out of the buying power: it stays part of the account, not of the free money.
        buys = [resting("11110", 1000), resting("22220", 1000)]
        plan = make(funds=funds(800_000, open_buys=2, open_yen=200_000), buys=buys)
        self.assertEqual((plan["slots"], codes(plan), plan["cash_after"]), (2, ["84250", "79840"], 800_000 - 222_700))
        cash = make(funds=funds(1_000_000, basis="cash", open_buys=2, open_yen=200_000), buys=buys)
        self.assertEqual((cash["cash_after"], cash["cash_after_pct"]), (plan["cash_after"], plan["cash_after_pct"]))
        # A buy of the CSV placed before the record is in it; one placed after is not, and is taken off once.
        known = make(funds=funds(800_000, open_buys=1, open_yen=200_000), buys=[resting("97570", 2000)])
        self.assertEqual((known["resting"], known["cash_after"]), (1, 800_000 - 255_400))
        later = make(funds=funds(1_000_000), buys=[resting("97570", 2000, datetime(2026, 12, 21, 8, 0))])
        self.assertEqual((later["resting"], later["cash_after"]), (1, 800_000 - 255_400))
        # Without a record the CSV still tells how many slots are taken, and no second order for the same stock.
        blind = make(buys=[resting("84250", 1353)])
        self.assertEqual((blind["slots"], codes(blind)), (3, ["79840", "84100", "27300"]))
        self.assertEqual(why(blind)["84250"], "もう買い注文が出ている")

    def test_unknown_or_conflicting_resting_orders_are_not_orderable(self):
        record = funds(800_000, open_buys=1, open_yen=200_000)
        for buys in ([], [resting("11110", 1000)], [resting("11110", None)],
                     [resting("11110", 1000), resting("22220", 1000)]):
            plan = make(funds=record, buys=buys)
            self.assertEqual(plan["status"], "unconfirmed")
            self.assertIsNone(plan["cash_after"])
        self.assertRaises(ValueError, funds, 800_000, open_yen=1)

    def test_fills_invalidate_the_record_until_confirmed_again(self):
        order = dict(resting("22220", 4000), live=False, filled=100)
        after = op.purchase_snapshot([order], [], TARGET)
        plan = make(800_000, purchases=after, now=at(2026, 12, 21, 10, 0))
        self.assertEqual((plan["status"], plan["cash_after"]), ("unconfirmed", None))
        record = dict(funds(400_000, at(2026, 12, 21, 10, 0)), purchases=after)
        plan = make(funds=record, held=[("22220", 400_000)], purchases=after, now=at(2026, 12, 21, 10, 1))
        self.assertEqual((plan["status"], plan["cash_after"]), ("ready", 177_300))
        partial = op.purchase_snapshot([dict(order, live=True, filled=50)], [], TARGET)
        self.assertEqual(make(800_000, purchases=partial)["status"], "unconfirmed")
        carried = dict(order, at=datetime(2026, 12, 18, 18), expires=None, file="stockorder(JP)_20261221.csv")
        self.assertTrue(op.purchase_snapshot([carried], [], TARGET)["fills"])

    def test_unlimited_shares_and_the_actual_stop_loss_of_a_lot(self):
        rules = dict(RULES, max_shares=None)
        candidates = [dict(offer("11110", 1980, 1920), max_loss_yen=1000),
                      dict(offer("22220", 1980, 1920), max_loss_yen=6000)]
        plan = op.make(candidates, rules, [], [], funds(800_000), DAY, TARGET, NOW)
        self.assertEqual(codes(plan), ["22220"])
        self.assertEqual(plan["loss"], 6000)
        self.assertIn("許容損失額", why(plan)["11110"])

    def test_only_waiting_unexpired_buys_rest(self):
        found = op.live_buys([resting("1", 1), resting("2", 1, expires=DAY), resting("3", 1, live=False),
                              dict(resting("4", 1), side="sell")], TARGET)
        self.assertEqual([o["code"] for o in found], ["1"])
        self.assertEqual(make(funds=funds(10 ** 6), buys=[dict(resting("1", None), at=datetime(2026, 12, 21, 8, 0))])["status"],
                         "unconfirmed")  # a market order: its yen is unknown

    def test_no_candidates_and_no_slots_are_normal_results(self):
        empty = make(1_000_000, rows=[])
        self.assertEqual(empty["status"], "empty")
        self.assertIn("候補ゼロ", "\n".join(op.lines(empty, "x", "y", ["朝の確認"])))
        full = make(1_000_000, held=[(f"{n}0000", 1000.0) for n in range(1, 6)])
        self.assertEqual((full["status"], full["orders"]), ("full", []))
        self.assertIn("空き枠ゼロ", "\n".join(op.lines(full, "x", "y")))

    def test_no_cap_on_names_leaves_cash_and_per_stock_limits(self):
        nocap = dict(RULES, max_names=None, max_orders=None)
        plan = make(5_000_000, rules=nocap, held=[(f"{n}0000", 1000.0) for n in range(1, 8)])
        self.assertEqual((plan["status"], len(plan["orders"]), plan["max_names"]), ("ready", 6, None))
        self.assertIn("上限なし", "\n".join(op.lines(plan, "x", "y")))
        short = make(1_000_000, rules=nocap)  # the cash kept after every fill now decides how many
        self.assertEqual(set(why(short).values()), {"約定後の現金が20%を割る"})
        self.assertLess(len(short["orders"]), 6)
        self.assertEqual(make(1_000_000, rules=nocap, funds=None)["status"], "unconfirmed")

    def test_limits_of_one_stock_and_of_the_number_of_orders(self):
        plan = make(5_000_000, rows=[("10000", 3500, 3400), *TOP])
        self.assertEqual((why(plan)["10000"], len(plan["orders"])), ("1銘柄の金額の上限", 4))
        self.assertEqual(len(make(5_000_000, rules=dict(RULES, max_orders=2))["orders"]), 2)
        self.assertEqual(why(make(5_000_000, rows=[("80200", 2500, 2400)])), {"80200": "保有中"})
        self.assertEqual(make(5_000_000, rules=dict(RULES, max_shares=50))["orders"], [])

    def test_the_crash_morning_allows_three_with_the_resting_ones(self):
        self.assertEqual(len(make(5_000_000, max_fills=3)["orders"]), 3)
        plan = make(funds=funds(5_000_000, open_buys=2, open_yen=1000), max_fills=3)
        self.assertEqual(len(plan["orders"]), 1)

    def test_unconfirmed_disclosures_stop_the_orders(self):
        plan = make(1_000_000)
        text = "\n".join(op.lines(plan, "12/21（月）", "x", wp.disclosure_checks(None)))
        self.assertIn("済むまで注文しません", text)
        self.assertNotIn("今日出せる", text)
        self.assertTrue(wp.disclosure_checks(dict(status="failed")))
        self.assertEqual(wp.disclosure_checks(dict(status="ok")), [])

    def test_unknown_holding_value_or_mismatch_is_a_problem(self):
        self.assertEqual(make(1_000_000, held=[("80200", None)])["status"], "unconfirmed")
        self.assertEqual(make(1_000_000, other_problems=["合わない"])["status"], "unconfirmed")

    def test_record_is_checked_and_read_back(self):
        path = Path(tempfile.mkdtemp()) / "funds.json"
        self.assertIsNone(op.load_funds(path))
        record = funds(123, open_buys=1, open_yen=5)
        op.save_funds(path, record)
        self.assertEqual(op.load_funds(path), record)
        for bad in (dict(yen=-1), dict(basis="x"), dict(open_buys=1), dict(when=datetime(2026, 12, 21))):
            self.assertRaises(ValueError, funds, **{"yen": 1, **bad})

    def test_funds_step_of_the_command(self):
        from stockpilot.__main__ import main

        path = Path(tempfile.mkdtemp()) / "funds.json"

        def run(*args):
            with patch("sys.argv", ["stockpilot", "holdings", "funds", "--funds", str(path), *args]), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return main()

        self.assertEqual(run("--buying-power", "800000", "--open-buys", "1", "--open-buys-yen", "87400",
                             "--at", "2026-12-21T07:30:00+09:00"), 0)
        self.assertEqual(op.load_funds(path), funds(800_000, open_buys=1, open_yen=87_400))
        with patch("stockpilot.trade_log.load", return_value=([dict(resting("22220", 1000), filled=50)], [])):
            self.assertEqual(run("--buying-power", "750000", "--open-buys", "1", "--open-buys-yen", "50000",
                                 "--at", "2026-12-21T10:30:00+09:00", "--file", str(path.parent / "empty.json")), 0)
        self.assertEqual(op.load_funds(path)["purchases"]["fills"], [["22220", "2026-12-21T07:00:00", "", 50]])
        self.assertRaises(SystemExit, run, "--buying-power", "800000")  # the resting orders were not told
        self.assertRaises(SystemExit, run, "--open-buys", "0", "--cash", "1", "--buying-power", "1")


class WholePageTest(TestCase):
    """The page written from files as the command does: the stock held first, then four orders out of six candidates."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        met = [dict(key="above_sma", label="20日平均", met=True)]
        plan = dict(target_pct=1.0, stop_pct=-3.0, max_sessions=3)
        self.codes = [f"{n}0000" for n in range(1, 7)]
        entries = [dict(code=c, name=f"N{c[0]}", status="buy", close=1000.0, conditions=met, cancel=[], breaks=[], plan=plan,
                        next_earnings=None, earnings_in_plan=False, disclosures=[], reasons=["自動：x"]) for c in self.codes]
        held = dict(code="80200", name="兼松", shares=100, bought_on="2026-12-18", price="2548",
                    plan=dict(target_pct=0.5, stop_pct=-5.0, max_sessions=3, target_limit=True, stop_order=True, exit_close=True))
        self.write("2026-12-18.json", dict(date="2026-12-18", checked_at="2026-12-18T18:00:00+09:00", market=None,
                                          positions=[dict(held, alerts=[], value_yen=252150.0, entry_adjusted=2548)],
                                          watchlist=dict(slots_free=4, rules=RULES, entries=entries)))
        self.write("holdings.json", dict(positions=[held]))
        self.write("watchlist.json", dict(rules=RULES, entries=[
            dict(code=c, name=f"N{c[0]}", added_on="2026-12-18", reasons=["自動：x"], buy=dict(above_sma=20), cancel=dict(until="2027-01-29"), plan=plan)
            for c in self.codes]))
        start = date(2026, 9, 1)
        self.bars = {c: [(start + timedelta(days=i), 1000.0, 1010.0, 985.0, 1000.0) for i in range(61)] for c in self.codes}

    def write(self, name, value):
        (self.dir / name).write_text(json.dumps(value, ensure_ascii=False))

    def page(self, made=at(2026, 12, 20, 22, 0), sections=True):
        sessions = [date(2026, 12, d) for d in (18, 21, 22, 23)]
        with patch.object(wp, "recent_bars", lambda *a, **k: self.bars), patch.object(wp, "ORDER_SECTIONS", sections):
            path = wp.make(self.dir, self.dir / "watchlist.json", None, DAY, self.dir / "out", self.dir / "supply", made,
                           sessions[1:], holdings_path=self.dir / "holdings.json", broker_dir=self.dir,
                           funds_path=self.dir / "funds.json", sessions=sessions)
        return path.read_text()

    def test_coverage_and_loss_limits_are_checked_on_the_finished_page(self):
        op.save_funds(self.dir / "funds.json", funds(1_000_000))
        saved = dict(date=str(TARGET), previous_session=str(DAY), checked_at=NOW.isoformat(), status="ok",
                     codes=[c[:4] for c in self.codes], names={}, held=[], rows={}, unread=[], failed={})
        self.write("2026-12-21-disclosures.json", saved)
        page = self.page(NOW)
        self.assertIn("開示未確認の銘柄 8020", page)
        self.assertNotIn("今日出せる新しい買い注文", page)
        saved["codes"].append("8020")
        saved["held"].append("8020")
        self.write("2026-12-21-disclosures.json", saved)
        self.assertIn("今日出せる新しい買い注文：4銘柄", self.page(NOW))
        watch = json.loads((self.dir / "watchlist.json").read_text())
        watch["rules"]["max_shares"] = None
        for entry in watch["entries"]:
            entry["max_loss_yen"] = 1000
        self.write("watchlist.json", watch)
        page = self.page(NOW)
        self.assertNotIn("今日出せる新しい買い注文", page)
        self.assertIn("許容損失額を超える 6銘柄", page)

    def test_a_position_only_in_the_csv_still_takes_a_slot(self):
        self.write("holdings.json", dict(positions=[]))
        with patch("stockpilot.trade_log.match", return_value=([], [dict(code="8020", name="兼松", shares=100)])):
            page = self.page()
        self.assertIn("注文CSVと保有記録の照合が必要", page)
        self.assertNotIn("個別株なし", page)
        self.assertIn("枠だけなら最大4銘柄", page)

    def test_the_list_shows_its_limits_when_no_slot_is_free(self):
        watch = json.loads((self.dir / "watchlist.json").read_text())
        watch["rules"]["max_names"] = 1  # the one name held fills every slot
        self.write("watchlist.json", watch)
        table = lambda text: text.split("## 買い候補の銘柄と指値")[1].split("今は買い注文を置かない")[0]
        text = self.page(sections=False)
        self.assertNotIn("該当なし", table(text))
        self.assertNotIn("条件を満たしたが枠がない", text)
        self.assertIn("N1（1000）", table(text))
        with patch.object(wp, "LIST_IGNORES_HOLDINGS", False):
            text = self.page(sections=False)
        self.assertIn("該当なし", table(text))
        self.assertIn("条件を満たしたが枠がない", text)

    def test_the_page_shows_no_cap(self):
        watch = json.loads((self.dir / "watchlist.json").read_text())
        watch["rules"]["max_names"] = None
        self.write("watchlist.json", watch)
        with patch.object(wp, "LIST_IGNORES_HOLDINGS", False):
            text = self.page(sections=False)
        self.assertIn("**保有の空き枠** 上限なし", text)
        self.assertNotIn("条件を満たしたが枠がない", text)

    def test_the_page_leaves_off_the_holdings_and_order_sections(self):
        text = self.page(sections=False)
        self.assertNotIn("## 保有株：先にすること", text)
        self.assertNotIn("## 今日の注文案", text)
        brief = text.split("## 今日のまとめ")[1].split("## この版の前提")[0]
        self.assertIn("- **保有** 兼松（8020）：期限12/22（火）。売り注文が有効か確かめる\n", brief)
        self.assertIn("枠だけなら最大4銘柄", brief)

    def test_from_the_files(self):
        text = self.page()
        order = [text.index(x) for x in ("## 開示の警告", "## 今日のまとめ", "## 保有株：先にすること", "## 今日の注文案", "## この版の前提", "## 買い候補の銘柄と指値")]
        self.assertEqual(order, sorted(order))
        brief, held, plan = (text[a:b] for a, b in zip(order[1:], order[2:4] + [order[4]]))
        self.assertIn("12/22（火）の引け", held)
        self.assertNotIn("12/23", held)
        self.assertIn("**今日買えた株の期限** 12/23（水）の引け", plan)
        self.assertIn("発注可能額は未確認", plan)
        self.assertIn("- **保有** 兼松（8020）：期限12/22（火）。売り注文が有効か確かめる\n", brief)
        self.assertIn("**まだ出さない。** 発注可能額は未確認（枠だけなら最大4銘柄、買付396,000円・", brief)
        self.assertIn("- **待つ理由** 買付余力の記録がありません。朝の開示確認がまだです\n- **見送り** 保有の枠がない 2銘柄", brief)
        self.assertEqual(plan.count(" 買い **"), 4)
        op.save_funds(self.dir / "funds.json", funds(1_000_000, at(2026, 12, 20, 21, 0)))
        plan = self.page().split("## 今日の注文案")[1].split("## この版の前提")[0]
        self.assertNotIn("未確認", plan)
        self.assertIn("済むまで注文しません", plan)  # the morning's disclosure check is still to come
