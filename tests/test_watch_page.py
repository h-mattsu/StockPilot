import json
import subprocess
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import TestCase

from stockpilot import watch_page as wp
from stockpilot import watch_publish as pub
from stockpilot import watch_market


def bars(closes, low_gap=0.02):
    start = date(2026, 9, 1)
    return [(start + timedelta(days=i), c, c * 1.01, c * (1 - low_gap), c) for i, c in enumerate(closes)]


def row(code, status, close, conditions, earnings=False, cancel=()):
    return dict(code=code, name=f"N{code}", status=status, close=close, conditions=conditions, cancel=list(cancel),
                breaks=["業績予想の下方修正"], next_earnings="2027-02-05", earnings_in_plan=earnings, disclosures=[],
                plan=dict(target_pct=3.0, stop_pct=-5.0, max_sessions=3))


class ReachSellsTest(TestCase):
    def test_prices_follow_the_range_and_only_the_measured_plan_has_them(self):
        plan = dict(target_pct=0.5, stop_pct=-3.0, max_sessions=3)
        self.assertEqual(wp.reach_sells("目安", 1000, plan, 0.02), {50: 1006, 30: 1010, 10: 1019})
        self.assertEqual(wp.reach_sells("目安", 1000, dict(plan, target_pct=3.0), 0.02), {})
        self.assertEqual(wp.reach_sells("目安", 1000, plan, None), {})

    def test_table_shows_the_suggested_limit_and_three_in_ten(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        entry = dict(row("10000", "buy", 1000.0, met), plan=dict(target_pct=0.5, stop_pct=-3.0, max_sessions=3))
        rows = wp.build(dict(watchlist=dict(slots_free=1, entries=[entry])), [], {"10000": bars([1000.0] * 61, low_gap=0.015)})
        table = wp.buy_table([(1, rows[0])])
        self.assertIn("| 5割で届く<br>売値（標準）<br>全銘柄計<br>当日50%<br>3日目まで77% | 3割で届く<br>売値<br>全銘柄計<br>当日32%<br>3日目まで66% | 1割で届く<br>売値<br>全銘柄計<br>当日11%<br>3日目まで44% | 損切り<br>−2%<br>この銘柄 | 損切り<br>−3%（基本）<br>この銘柄 |", table[0])
        # Bought at 990, daily range 2.5%: +0.82%, +1.32% and +2.39%, down to the tick; the standard is the first.
        self.assertIn("終値 1,000円<br>標準の注文例<br>買い 990円<br>売り 998円 | ", table[2])
        self.assertIn("**目安 990円**<br>−1.0% | 100% | **998円**<br>+0.8% | 1,003円<br>+1.3% | 1,013円<br>+2.3% | 970円", "\n".join(table))

    def test_the_standard_plan_gets_the_three_sell_prices(self):
        from stockpilot.daily_picks import DEFAULT_PLAN

        self.assertEqual(wp.MEASURED_PLAN, {k: DEFAULT_PLAN[k] for k in wp.MEASURED_PLAN})
        self.assertEqual(set(wp.reach_sells("目安", 990, dict(DEFAULT_PLAN), 0.025)), {50, 30, 10})

    def test_shares_by_session_are_the_measured_ones(self):
        found = json.loads((Path(wp.__file__).parent.parent / "docs/analysis/mini-swing/reach-days.json").read_text())
        days = found["results"]["目安"]["by_day"]
        for shown, day in ((wp.REACH_DAY1, "1"), (wp.REACH_DAY3, "3")):
            self.assertEqual(shown, {int(s): round(v) for s, v in days[day]["reached"].items()})
        for n, day in enumerate(("1", "3")):
            self.assertEqual({k: v[n] for k, v in wp.TOUCHED.items()}, {float(k): round(v) for k, v in days[day]["touched"].items()})
        guide = "\n".join(wp.SELL_GUIDE)
        for day, name in (("1", "3割で届く売値・当日の引けで売る"), ("3", "3割で届く売値・3営業日目の引けまで待つ")):
            sale = days[day]["sale"]
            mean = f"{sale['mean_pct']:+.2f}".replace("-", "−")
            self.assertIn(f"| {name} | {sale['win_pct']:.0f}% | {sale['loss_3_pct']:.0f}% | {mean}% | −{-sale['worst_pct']:.1f}% |", guide)


class WatchPageTest(TestCase):
    def test_a_held_stock_with_a_disclosure_says_read_it(self):
        held = dict(status="held", close=100.0, group=2, cancel=[], earnings_in_plan=False)
        self.assertEqual([wp.verdict(dict(held, waiting=w)) for w in (None, "開示あり", "決算の直後", "開示を確認できず")],
                         ["保有中", "保有中・開示あり：すぐ読む", "保有中・開示あり：すぐ読む", "保有中・開示を確認できず"])

    def test_ticks_and_fill_rates(self):
        self.assertEqual(wp.tick_floor(2561.5 * 0.99), 2535)
        self.assertEqual(wp.tick_floor(3567), 3565)  # 5-yen ticks above 3,000
        rates = wp.fill_rates(bars([100.0] * 61, low_gap=0.015))
        self.assertEqual((rates[0.01], rates[0.02]), (1.0, 0.0))

    def test_a_plan_through_the_results_stays_a_candidate(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        through = dict(row("30000", "buy", 1000.0, met), earnings_through=True)
        rows = wp.build(dict(watchlist=dict(slots_free=1, entries=[through])), [], {"30000": bars([1000.0] * 61, low_gap=0.015)})
        self.assertEqual(rows[0]["group"], 0)
        self.assertTrue(wp.verdict(rows[0]).endswith("（保有中に決算・またぐ前提）"))

    def test_a_plan_held_for_months_orders_at_the_users_price(self):
        met = [dict(key="at_or_below", label="終値 1,000円以下", met=True)]
        plan = dict(stop_pct=-8.0, max_sessions=60, through_earnings=True)
        months = dict(row("30000", "buy", 990.0, met), plan=plan, earnings_through=True)
        wide = bars([1000.0, 920.0] * 40 + [990.0], low_gap=0.05)  # a wide mover: the mini-swing screens would drop it
        rows = wp.build(dict(watchlist=dict(slots_free=1, entries=[months])), [dict(code="30000", buy=dict(at_or_below=1000.0))],
                        {"30000": wide})
        r = rows[0]
        self.assertEqual((r["group"], r["wide"], r["still"], r["hard_fill"], r["deep"]), (0, False, False, False, None))
        self.assertEqual((r["pick"]["price"], r["raised"], r["lowered"]), (990, None, None))  # the close is under 1,000
        self.assertTrue(wp.is_candidate(r))
        self.assertEqual([o["name"] for o in r["options"]], ["目安"])
        self.assertEqual(wp.stopped(r["options"][0]["exits"]), "数か月持つので数えない")
        self.assertEqual(r["options"][0]["stop"], 910)
        cheaper = wp.build(dict(watchlist=dict(slots_free=1, entries=[dict(months, close=1050.0, status="wait")])),
                           [dict(code="30000", buy=dict(at_or_below=1000.0))], {"30000": wide})[0]
        self.assertEqual((cheaper["group"], cheaper["pick"]["price"]), (1, 1000))  # the user's price under the close
        swing = wp.build(dict(watchlist=dict(slots_free=1, entries=[dict(months, plan=dict(plan, through_earnings=None))])),
                         [dict(code="30000", buy=dict(at_or_below=1000.0))], {"30000": wide})[0]
        self.assertTrue(swing["wide"])  # the same stock on a short plan

    def test_a_list_held_for_months_gets_its_own_table_and_no_mini_swing_text(self):
        met = [dict(key="at_or_below", label="終値 1,000円以下", met=True)]
        plan = dict(stop_pct=-8.0, max_sessions=60, through_earnings=True)
        months = dict(row("30000", "buy", 990.0, met), plan=plan, earnings_through=True)
        rows = wp.build(dict(watchlist=dict(slots_free=1, entries=[months])), [dict(code="30000", buy=dict(at_or_below=1000.0))],
                        {"30000": bars([1000.0] * 61, low_gap=0.015)})
        text = "\n".join(wp.lines("2026-12-25", rows, 1))
        self.assertIn("## 数か月持つ銘柄（決算をまたぐ前提）", text)
        self.assertIn("| 1 | N30000（3000） | 終値条件を満たした（保有中に決算・またぐ前提） | 990円 | **990円**<br>終値と同じ | 100% | 910円<br>−8% | "
                      "60営業日目の引け | 2027-02-05（推定） |", text)
        self.assertIn("損切りの逆指値（買えた値段の−8%）を置く。利益確定の指値は置かない", text)
        for swing in ("## 買い候補の銘柄と指値", "5割で届く", "## 深い指値・当日売り", "3営業日目の引けまで", "## 指値ごとの届きやすさ", "注："):
            self.assertNotIn(swing, text)
        mixed = wp.build(dict(watchlist=dict(slots_free=2, entries=[months, row("20000", "buy", 1000.0, met)])), [],
                         {c: bars([1000.0] * 61, low_gap=0.015) for c in ("20000", "30000")})
        text = "\n".join(wp.lines("2026-12-25", mixed, 2))
        self.assertIn("## 数か月持つ銘柄（決算をまたぐ前提）", text)
        self.assertIn("## 買い候補の銘柄と指値", text)
        self.assertNotIn("N30000（3000）**", text.split("## 買い候補の銘柄と指値")[1].split("## 買う条件")[0])

    def test_order_and_limits(self):
        report = dict(watchlist=dict(slots_free=3, entries=[
            row("10000", "wait", 1000.0, [dict(key="at_or_below", label="終値 960円以下", met=False)]),
            row("20000", "buy", 1000.0, [dict(key="above_sma", label="20日平均", met=True)]),
            row("30000", "buy", 1000.0, [dict(key="above_sma", label="20日平均", met=True)], earnings=True),
            row("40000", "held", 1000.0, []),
            row("50000", "wait", 1000.0, [dict(key="at_or_below", label="終値 990円以下", met=False)])]))
        entries = [dict(code="10000", buy=dict(at_or_below=960.0)), dict(code="50000", buy=dict(at_or_below=990.0))]
        history = {c: bars([1000.0] * 61, low_gap=0.015) for c in ("10000", "20000", "30000", "40000", "50000")}
        rows = wp.build(report, entries, history)
        self.assertEqual([r["code"] for r in rows], ["20000", "50000", "10000", "30000", "40000"])
        buy = rows[0]
        # Lows 1.5% under each close: -0.5% and -1% always filled, -2% never; the deepest at 30%+ is -1%.
        self.assertEqual((buy["pick"]["price"], buy["pick"]["fill_pct"]), (990, 100))
        self.assertEqual(buy["plan_prices"], (1019, 940))
        self.assertNotIn("own", rows[1]["pick"])  # -1% is 990, not above the user's 990
        self.assertTrue(rows[2]["pick"]["own"])  # never above the user's own price
        self.assertEqual(rows[2]["pick"]["price"], 960)
        text = "\n".join(wp.lines("2026-12-17", rows, 3))
        self.assertIn("**終値条件を満たした** 1銘柄", text)
        self.assertIn("| 5割で届く<br>売値（標準）<br>全銘柄計<br>当日50%<br>3日目まで77% | 3割で届く<br>売値<br>全銘柄計<br>当日32%<br>3日目まで66% | 1割で届く<br>売値<br>全銘柄計<br>当日11%<br>3日目まで44% | 損切り<br>−2%<br>この銘柄 | 損切り<br>−5%（基本）<br>この銘柄 |", text)
        stock = "| **1 N20000（2000）**<br>終値条件を満たした<br>終値 1,000円 | "
        self.assertIn(stock + "**目安 990円**<br>−1.0% | 100% | **1,019円**<br>自分の決まり +3% | — | — | "
                      "970円<br>過去58回中<br>0回 損切り | **940円**<br>過去58回中<br>0回 損切り |", text)
        # A row for each buy limit, sold from its own price: +3% of 995 is 1,024.
        self.assertIn(stock + "上げる 995円<br>−0.5% | 100% | **1,024円**<br>自分の決まり +3% | — | — | ", text)
        self.assertIn(stock + "下げる 985円<br>−1.5% | 0% | **1,014円**<br>自分の決まり +3% | — | — | ", text)
        self.assertIn("**今は買い注文を置かない4銘柄**", text)
        self.assertIn("| 3 | N10000（1000） | 待つ | 1,000円 | 960円（−4.0%） | 0% |", text)
        for n in range(1, 6):  # every stock of the list is there
            self.assertTrue(f"| **{n} N" in text or f"| {n} | N" in text, n)
        self.assertIn("**監視** 5銘柄", text)

    def test_buyable_in_screen_order(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=3, entries=[row(c, "buy", 1000.0, met) for c in ("10000", "20000", "30000")]))
        history = {c: bars([1000.0] * 61) for c in ("10000", "20000", "30000")}
        rows = wp.build(report, [], history, {"30000": 2, "10000": 25})
        self.assertEqual([r["code"] for r in rows], ["30000", "10000", "20000"])  # not in the screen: last

    def test_thirty_percent_rule_and_hard_fills_left_out(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=2, entries=[row(c, "buy", 1000.0, met) for c in ("10000", "20000", "30000")]))
        # 10000: every low 1.5% under (-1% fills 100%). 20000: -1% filled on 16 of 60 days (27%), -0.5% always.
        # 30000: the lows never go below -0.5% (0%): even the shallowest limit is hard to fill.
        mixed = [(date(2026, 9, 1) + timedelta(days=i), 1000.0, 1010.0, 985.0 if i % 60 < 16 else 993.0, 1000.0)
                 for i in range(61)]
        history = {"10000": bars([1000.0] * 61, low_gap=0.015), "20000": mixed,
                   "30000": bars([1000.0] * 61, low_gap=0.004)}
        rows = wp.build(report, [], history, {"30000": 1, "20000": 2, "10000": 3})
        self.assertEqual([r["code"] for r in rows], ["20000", "10000", "30000"])  # the hard one goes last
        self.assertEqual((rows[0]["pick"]["price"], rows[0]["pick"]["fill_pct"]), (995, 100))  # 27% < 30%: -0.5%
        self.assertTrue(rows[2]["hard_fill"])
        text = "\n".join(wp.lines("2026-12-17", rows, 3))
        self.assertIn("**終値条件を満たした** 3銘柄（うち届きにくい・値動きが小さすぎる・大きすぎる・開示で見送り 1銘柄は候補から外す）", text)
        self.assertIn("| 3 | N30000（3000） | 条件達成・届きにくい（候補外） | 1,000円 | 995円（−0.5%） | 0% |", text)

    def test_raised_limit_is_one_step_up_and_never_above_the_close_or_own_price(self):
        history = bars([1000.0] * 61, low_gap=0.015)
        up = wp.raised_limit(1000.0, dict(price=990), history)
        self.assertEqual((up["price"], up["fill_pct"], round(up["depth_pct"], 6)), (995, 100, 0.5))
        self.assertEqual(wp.raised_limit(1000.0, dict(price=995), history)["price"], 1000)  # the close, no higher
        self.assertIsNone(wp.raised_limit(1000.0, dict(price=1000), history))
        option = dict(name="上げる", price=1439, depth_pct=0.03, fill_pct=78, sells={}, exits=None, stop=1367,
                      tight=dict(price=1410, exits=None))
        one = dict(code="23310", name="N", group=0, status="buy", close=1439.5, cancel=[], earnings_in_plan=False,
                   max_yen=None, options=[option], plan=dict(stop_pct=-5.0))
        self.assertIn("| 上げる 1,439円<br>終値と同じ | 78% | — | — | — | 1,410円<br>過去の例なし | **1,367円**<br>過去の例なし |", wp.buy_table([(1, one)])[-1])
        # A stock with its own plan says so in the cell.
        own = dict(one, plan=dict(stop_pct=-8.0))
        self.assertIn("**1,367円**（−8%）<br>", wp.buy_table([(1, one), (2, one), (3, own)])[-1])
        self.assertTrue(wp.buy_table([])[-1].startswith("| 該当なし |"))  # the widget keeps its place
        self.assertIsNone(wp.raised_limit(1000.0, dict(price=990), history, ceiling=992))  # the user's own price

    def test_the_lead_names_no_orders_and_no_rule_to_cancel_by_hand(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        codes = ("10000", "20000", "30000", "40000")
        report = dict(watchlist=dict(slots_free=2, entries=[row(c, "buy", 1000.0, met) for c in codes]))
        rows = wp.build(report, [], {c: bars([1000.0] * 61, low_gap=0.015) for c in codes})
        text = "\n".join(wp.lines("2026-12-17", rows, 2))
        self.assertIn("**保有の空き枠** 2銘柄", text)
        for word in ("約定したら、残り", "買ってもいい", "おすすめ", "買い注文を置く候補"):
            self.assertNotIn(word, text)

    def test_max_orders_rule_is_checked(self):
        from stockpilot import watchlist
        path = Path(tempfile.mkdtemp()) / "w.json"
        for value, good in ((10, True), (None, True), (0, False), (True, False), ("10", False)):
            path.write_text(json.dumps(dict(rules=dict(max_orders=value), entries=[])))
            if good:
                self.assertEqual(watchlist.load(path)[0]["max_orders"], value)
            else:
                self.assertRaises(ValueError, watchlist.load, path)

    def test_a_stock_that_hardly_moves_is_left_out(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=2, entries=[row(c, "buy", 1000.0, met) for c in ("10000", "20000")]))
        # 10000 moves 0.2% a day but gaps, so its limits still look reachable: only the range leaves it out.
        still = [(d, c, c * 1.001, c * 0.999, c) for d, _, _, _, c in bars([1000.0, 980.0] * 31)]
        rows = wp.build(report, [], {"10000": still, "20000": bars([1000.0] * 61, low_gap=0.015)}, {"10000": 1, "20000": 2})
        self.assertEqual([(r["code"], r["still"], r["hard_fill"]) for r in rows],
                         [("20000", False, False), ("10000", True, False)])
        text = "\n".join(wp.lines("2026-12-17", rows, 2))
        self.assertEqual([o["code"] for o in wp.offers(rows)], ["20000"])
        self.assertIn("条件達成・ほとんど動かない（候補外）", text)

    def test_wide_movers_get_only_the_deep_limit(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        codes = ("10000", "20000", "30000", "40000", "50000")
        entries = [row(c, "buy", 1000.0, met) for c in codes[:4]]
        entries.append(row("50000", "wait", 1000.0, [dict(key="at_or_below", label="終値 990円以下", met=False)]))
        report = dict(watchlist=dict(slots_free=4, rules=dict(max_yen=300000), entries=entries))
        wide = bars([1000.0] * 70, low_gap=0.03)  # 4% a day
        wide[40] = wide[40][:3] + (900.0, 1000.0)  # one fall of 10%: the only fill of -7% in 60 sessions
        under = [b[:4] + (1001.0,) if i == 60 else b for i, b in enumerate(wide)]  # the close under its average
        history = dict({c: under for c in codes}, **{"10000": bars([1000.0] * 70, low_gap=0.015)})
        rows = wp.build(report, [dict(code="50000", buy=dict(at_or_below=990.0))], history,
                        {"20000": 1, "30000": 2, "40000": 3, "10000": 4})
        self.assertEqual([r["code"] for r in rows], ["10000", "20000", "30000", "40000", "50000"])
        self.assertEqual((rows[0]["wide"], rows[0]["deep"], rows[1]["deep"]["price"]), (False, None, 930))
        text = "\n".join(wp.lines("2026-12-17", rows, 4))
        # The ordinary one first, then at most two deep ones; they share the account's slots (order_plan).
        self.assertEqual([(o["code"], o["limit"], o["until"]) for o in wp.offers(rows)],
                         [("10000", 990, "3営業日目の引け"), ("20000", 930, "当日の引け"), ("30000", 930, "当日の引け")])
        deadlines = wp.new_deadline(wp.offers(rows)[:2], [date(2026, 12, d) for d in (18, 21, 22)])
        self.assertIn("12/18（金）の引け（買った当日。持ち越さない） N20000", deadlines)
        self.assertIn("12/22（火）の引け（買付日を含む3営業日目） N10000", deadlines)
        self.assertNotIn("N30000", deadlines)
        self.assertIn("| 2 | N20000（2000） | 条件達成・値動き大（別の表へ） | 1,000円 | — |", text)
        self.assertIn("| 5 | N50000（5000） | 待つ（値動き大） | 1,000円 | — |", text)
        self.assertIn("| N30000（3000）<br>終値 1,000円<br>値幅 4.0% | **条件を満たす** | **930円**<br>−7.0% | 2% | "
                      "939円 | 957円 | 976円 | 883円 |", text)
        self.assertIn("| N40000（4000）<br>終値 1,000円<br>値幅 4.0% | 控え | **930円**", text)
        self.assertIn("| N50000（5000）<br>終値 1,000円<br>値幅 4.0% | 見送り<br>買う条件の前 | — |", text)
        # Not under its 20-day average: passed over. A limit under the price that ends the watch says so.
        self.assertIn("見送り<br>20日平均より上 | — |", "\n".join(wp.deep_section([dict(rows[1], sma20=1000.0)])))
        self.assertIn("**条件を満たす**<br>監視をやめる950円より下 |",
                      "\n".join(wp.deep_section([dict(rows[1], cancel_terms=dict(below=950.0))])))
        fills = pub.header_fills("深い指値・当日売り", ["銘柄", "判定", "深い指値<br>（終値から）", "+1%<br>当日", "さらに−5%<br>当日"])
        self.assertEqual(fills, [pub.PLAIN, pub.PLAIN, pub.BUY, pub.SELL, pub.SELL])

    def test_nearly_met_stocks_are_ordered_in_advance(self):
        unmet = lambda level: [dict(key="below_sma", label="終値が20日平均より下", met=False, level=level)]
        entries = [row("10000", "wait", 1000.0, unmet(990.0)), row("20000", "wait", 1000.0, unmet(996.0)),
                   row("30000", "wait", 1000.0, unmet(984.0)),  # 1.6% above
                   row("40000", "wait", 1000.0, unmet(996.0)),  # no target: the ETF
                   row("50000", "wait", 1000.0, unmet(996.0) + [dict(key="not_before", label="日付", met=False)]),
                   row("60000", "buy", 1000.0, [dict(key="above_sma", label="20日平均", met=True)]),
                   row("70000", "wait", 1000.0, unmet(996.0)),  # moves 4% a day
                   row("80000", "wait", 1000.0, unmet(996.0), cancel=["やめる"])]
        entries[3]["plan"] = dict(stop_pct=-3.0, max_sessions=20)
        history = {e["code"]: bars([1000.0] * 61, low_gap=0.03 if e["code"] == "70000" else 0.015) for e in entries}
        rows = wp.build(dict(watchlist=dict(slots_free=3, entries=entries)), [], history)
        self.assertEqual([r["code"] for r in wp.ordered(rows) if wp.is_candidate(r)], ["60000", "20000", "10000"])
        self.assertTrue(all(x["price"] <= 996 for r in rows if r["code"] == "20000" for x in r["options"]))
        self.assertEqual([r["code"] for r in wp.ordered(rows)][:3], ["60000", "20000", "10000"])
        text = "\n".join(wp.lines("2026-12-17", rows, 3))
        self.assertIn("**終値条件を満たした** 1銘柄 ／ **条件の手前で先に指値を置ける** 2銘柄", text)
        self.assertEqual([o["code"] for o in wp.offers(rows)], ["60000", "20000", "10000"])
        self.assertIn("| **2 N20000（2000）**<br>先に指値を置く（20日平均まであと0.4%）<br>終値 1,000円 | ", text)

    def test_deep_limit_keeps_to_the_price_limit(self):
        self.assertEqual(wp.deep_limit(1000.0)["price"], 930)
        self.assertEqual(wp.deep_limit(1000.0, ceiling=900)["price"], 900)  # never above the user's own price
        self.assertIsNone(wp.deep_limit(1000.0, ceiling=700))  # 1,000 yen: 300 yen down at most
        self.assertIsNone(wp.deep_limit(60000.0))

    def test_lowered_limit_is_one_step_down(self):
        history = bars([1000.0] * 61, low_gap=0.018)
        down = wp.lowered_limit(1000.0, dict(price=990), history)
        self.assertEqual((down["price"], down["fill_pct"], round(down["depth_pct"], 6)), (985, 100, 1.5))
        self.assertEqual(wp.lowered_limit(1000.0, dict(price=995), history)["price"], 990)
        self.assertEqual(wp.lowered_limit(1000.0, dict(price=985), history)["fill_pct"], 0)  # 980 was never reached
        self.assertIsNone(wp.lowered_limit(1000.0, dict(price=950), history))

    def test_exit_rates_follow_the_plan_after_a_fill(self):
        plan = dict(target_pct=3.0, stop_pct=-5.0, max_sessions=3)
        d = date(2026, 9, 1)
        base, flat = (d, 1000.0, 1000.0, 1000.0, 1000.0), (d, 990.0, 1000.0, 985.0, 990.0)

        def after(*days):  # one signal day, then the three sessions: limit 990, target 1,019, stop 940
            return wp.exit_rates([base, *days], 0.01, plan)

        self.assertEqual(after(flat, (d, 1000.0, 1020.0, 990.0, 1000.0), flat), dict(fills=1, target=1, target_max=1, stop=0, stop_min=0))
        self.assertEqual(after(flat, (d, 1000.0, 1019.0, 990.0, 1000.0), flat)["target"], 0)  # only touched
        self.assertEqual(after(flat, (d, 1000.0, 1030.0, 940.0, 1000.0), flat), 
                         dict(fills=1, target=0, target_max=0, stop=1, stop_min=0))  # both
        self.assertEqual(after((d, 1000.0, 1030.0, 985.0, 1000.0), flat, flat),
                         dict(fills=1, target=0, target_max=1, stop=0, stop_min=0))  # high before the fill?
        self.assertEqual(after((d, 1000.0, 1030.0, 985.0, 1025.0), flat, flat)["target"], 1)
        # Opened at 950, below the limit: bought there, so the target is 978 and the stop 902.
        self.assertEqual(after((d, 950.0, 975.0, 930.0, 960.0), (d, 960.0, 980.0, 950.0, 970.0), flat),
                         dict(fills=1, target=1, target_max=1, stop=0, stop_min=0))
        self.assertIsNone(after(base, flat, flat))  # never filled
        self.assertIsNone(after(flat, flat))  # the holding period is not over

    def test_stop_counts_use_the_sale_the_page_shows(self):
        """Counted with a fixed +1% the trade was over before the stop; with the page's price it was stopped out."""
        d = date(2026, 9, 1)
        plan = dict(target_pct=0.5, stop_pct=-3.0, max_sessions=3)
        days = [(d, 1000.0, 1010.0, 990.0, 1000.0)] * 25  # 2% a day
        days += [(d, 1000.0, 1000.0, 985.0, 990.0), (d, 990.0, 1001.0, 990.0, 995.0), (d, 990.0, 990.0, 950.0, 960.0)]
        fixed, shown = wp.exit_rates(days, 0.01, plan, 3), wp.exit_rates(days, 0.01, plan, 3, multiple=2.0)
        self.assertEqual((fixed["target"], fixed["stop"]), (1, 0))
        self.assertEqual((shown["target"], shown["stop"]), (0, 1))

    def test_simulation_bounds_the_fill_day_high(self):
        plan = dict(target_pct=3.0, stop_pct=-5.0, max_sessions=3)
        d = date(2026, 9, 1)
        base, flat = (d, 1000.0, 1000.0, 1000.0, 1000.0), (d, 990.0, 995.0, 985.0, 990.0)
        # Bought at 990 on a day whose high (1,005) may have come first; +1% is 999. Then flat: sold at 990.
        one = wp.simulate([base, (d, 1000.0, 1005.0, 985.0, 990.0), flat, flat], 0.01, plan)
        self.assertEqual((one["fills"], one["days"], one["drop"]), (1, 1, 0))
        self.assertEqual(one["targets"][1.0], dict(hits=[0, 1], mean=[0.0, 9.0]))
        # A gap above the target sells at the open; a gap below the stop (940) too.
        up = wp.simulate([base, flat, (d, 1010.0, 1020.0, 1005.0, 1010.0), flat], 0.01, plan)
        self.assertEqual(up["targets"][1.0], dict(hits=[1, 1], mean=[20.0, 20.0]))
        down = wp.simulate([base, flat, (d, 930.0, 1020.0, 920.0, 1010.0), flat], 0.01, plan)
        self.assertEqual((down["targets"][1.0], down["drop"]), (dict(hits=[0, 0], mean=[-60.0, -60.0]), 1))
        self.assertIsNone(wp.simulate([base, base, flat, flat], 0.01, plan))

    def test_simulation_agrees_with_the_exit_rates_and_lists_the_calm_first(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=2, entries=[
            dict(row(c, "buy", 1000.0, met), plan=dict(target_pct=1.0, stop_pct=-3.0, max_sessions=1))
            for c in ("10000", "20000")]))
        calm = bars([1000.0] * 61, low_gap=0.015)
        falls = [b[:3] + (960.0,) + b[4:] if i % 10 == 5 else b for i, b in enumerate(calm)]  # 3% under the purchase
        rows = wp.build(report, [], {"10000": falls, "20000": calm})
        for r in rows:
            sim = next(s for name, _, s in r["sims"] if name == "目安")
            exits = next(x["exits"] for x in r["options"] if x["name"] == "目安")
            self.assertEqual((sim["fills"], sim["targets"][1.0]["hits"]),
                             (exits["fills"], [exits["target"], exits["target_max"]]))
        table = [x for x in wp.sim_section(rows) if x.startswith("| N")]
        self.assertEqual(len(table), 5)  # the lowered limit of the calm one (985) never filled: no row
        self.assertTrue(table[0].startswith("| N20000（2000） | 上げる 995円<br>60/60回 | 0% |"), table[0])
        self.assertIn("| **目安 990円**<br>", table[1])
        self.assertIn("<br>100%", table[1])
        self.assertEqual(wp.span(62.4, 87.2, lambda v: f"{v:.0f}", "%"), "62〜87%")

    def test_touching_the_limit_is_not_a_fill(self):
        # Lows exactly 1% under each close: the -1% limit (990) is touched, never gone through.
        rates = wp.fill_rates(bars([1000.0] * 61, low_gap=0.01))
        self.assertEqual((rates[0.005], rates[0.01]), (1.0, 0.0))

    def test_sell_deadline_and_lot_over_the_cap(self):
        from datetime import date

        report = dict(watchlist=dict(slots_free=1, rules=dict(max_yen=300000), entries=[
            row("10000", "buy", 3540.0, [dict(key="above_sma", label="20日平均", met=True)])]))
        rows = wp.build(report, [dict(code="10000", buy=dict(above_sma=20))],
                        {"10000": bars([3540.0] * 61, low_gap=0.015)})
        text = wp.lead("2026-12-17", rows, 1, [date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 22)])
        self.assertIn("**注文対象日** 12/18（金）", text)
        self.assertEqual(wp.new_deadline(wp.offers(rows), [date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 22)]),
                         "12/22（火）の引け（買付日を含む3営業日目）")
        self.assertEqual(wp.new_deadline(wp.offers(rows), [date(2026, 12, 18)]), "未確認")
        rows[0]["plan"] = dict(rows[0]["plan"], max_sessions=1)
        self.assertIn("12/18（金）の引け（買った当日。持ち越さない）", wp.new_deadline(wp.offers(rows), [date(2026, 12, 18)]))
        self.assertIn("100株は上限超え", "\n".join(wp.body(rows)))

    def test_evening_and_morning_keep_the_same_page_sections_and_orders(self):
        day = date(2026, 12, 17)
        target = date(2026, 12, 18)
        made = datetime(2026, 12, 17, 18, 5)
        pre = dict(checked_at="2026-12-18T07:00:00+09:00", expected_us_session="2026-12-17",
                   us=dict(SP500=dict(date="2026-12-17", label="S&P 500", value=6974.08,
                                      change_1_obs_pct=1.17, source="Cboe")))
        report = dict(watchlist=dict(entries=[row("10000", "buy", 1000.0, [])]))
        rows = wp.build(report, [], {"10000": bars([1000.0] * 61)})
        history = watch_market.sensitivity(None, [], {}.get, str)
        evening = wp.lines(day, rows, 1, watch_market.lines({}, None, target), wp.stamp(made), [target], history)
        morning = wp.lines(day, rows, 1, watch_market.lines({}, pre, target),
                           wp.stamp(datetime(2026, 12, 18, 7, 2), pre), [target], history)
        self.assertEqual(evening[2], "**夕方版** ／ 更新 2026-12-17 18:05 JST")
        self.assertEqual(morning[2], "**朝版** ／ 更新 2026-12-18 07:02 JST")
        sections = [line for line in evening if line.startswith("## ")]
        self.assertEqual(sections, [line for line in morning if line.startswith("## ")])
        order = [sections.index(x) for x in ("## 買い候補の銘柄と指値", "## 買えた後の売り方（3営業日目の引けまで）",
                                             "## 深い指値・当日売り（値動きの大きい銘柄）", "## 買う条件・やめる理由・メモ")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("## 指値ごとのシミュレーション（過去60日で買えていたら）", sections)  # left off (2026-12-21)
        self.assertEqual(evening[evening.index("## 買い候補の銘柄と指値"):], morning[morning.index("## 買い候補の銘柄と指値"):])

    def test_a_stock_held_back_by_the_morning_check_is_no_candidate(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=2, entries=[row(c, "buy", 1000.0, met) for c in ("10000", "20000")]))
        rows = wp.build(report, [], {c: bars([1000.0] * 61, low_gap=0.015) for c in ("10000", "20000")}, None,
                        lambda code: "開示あり" if code == "10000" else None)
        self.assertEqual([r["code"] for r in rows if wp.is_candidate(r)], ["20000"])
        text = "\n".join(wp.lines("2026-12-17", rows, 2, news="未確認"))
        self.assertIn("見送り（開示あり）", text)
        self.assertEqual([o["code"] for o in wp.offers(rows)], ["20000"])
        self.assertIn("- **朝の開示確認** 未確認", text)

    def test_deep_limits_only_after_a_us_crash(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=4, entries=[row(c, "buy", 1000.0, met) for c in ("10000", "20000")]))
        rows = wp.build(report, [], {c: bars([1000.0] * 61, low_gap=0.015) for c in ("10000", "20000")}, None,
                        lambda code: "開示あり" if code == "20000" else None)
        calm = "\n".join(wp.lines("2026-12-17", rows, 4))
        self.assertNotIn("米国急落", calm)
        text = "\n".join(wp.lines("2026-12-17", rows, 4, crash=-3.4))
        self.assertIn("- **米国急落の朝（S&P 500 -3.40%）**", text)
        self.assertIn("同時に出す買い注文は3銘柄まで（深い指値も含む）", text)
        self.assertEqual([(o["code"], o["limit"], o["stop"], o["until"]) for o in wp.offers(rows, -3.4)],
                         [("10000", 960, 931, "当日の引け")])  # that morning's limit, not the ordinary 990
        self.assertIn("（買った当日。持ち越さない）", wp.new_deadline(wp.offers(rows, -3.4), [date(2026, 12, 18)]))
        self.assertLess(text.index("## 米国急落の朝の指値"), text.index("## 買い候補の銘柄と指値"))
        section = text[text.index("## 米国急落の朝の指値"):text.index("## 買い候補の銘柄と指値")]
        self.assertIn("| **N10000（1000）**<br>終値 1,000円 | **960円**<br>−4.0% | 931円 | 96,000円 |", section)
        self.assertIn("**950円**<br>−5.0% | 921円 | 95,000円 |", section)
        self.assertNotIn("N20000", section)  # held back by the morning's disclosures

    def test_a_stock_held_for_months_keeps_its_terms_after_a_us_crash(self):
        met = [dict(key="at_or_below", label="終値 1,000円以下", met=True)]
        months = dict(row("30000", "buy", 990.0, met), plan=dict(stop_pct=-8.0, max_sessions=60, through_earnings=True))
        rows = wp.build(dict(watchlist=dict(slots_free=1, entries=[months])), [dict(code="30000", buy=dict(at_or_below=1000.0))],
                        {"30000": bars([1000.0] * 61, low_gap=0.015)})
        self.assertEqual([(o["limit"], o["stop"], o["sessions"], o["until"]) for o in wp.offers(rows, -3.4)],
                         [(990, 910, 60, "60営業日目の引け")])
        section = "\n".join(wp.crash_section(rows, -3.4))
        self.assertIn("数か月持つ銘柄（決算をまたぐ前提）はこの表を使いません", section)
        self.assertIn("今日は買い注文を置く候補がありません", section)

    def test_warning_only_after_a_us_surge(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=4, entries=[row("10000", "buy", 1000.0, met)]))
        rows = wp.build(report, [], {"10000": bars([1000.0] * 61, low_gap=0.015)}, None, lambda code: None)
        calm = "\n".join(wp.lines("2026-12-17", rows, 4))
        self.assertNotIn("米国急騰", calm)
        text = "\n".join(wp.lines("2026-12-17", rows, 4, surge=3.4))
        self.assertIn("- **米国急騰の朝（S&P 500 +3.40%）**", text)
        self.assertLess(text.index("## 米国急騰の朝の注意"), text.index("## 買い候補の銘柄と指値"))
        self.assertNotIn("米国急落", text)
        self.assertEqual(text[text.index("## 買い候補の銘柄と指値"):], calm[calm.index("## 買い候補の銘柄と指値"):])  # prices unchanged

    def test_surge_numbers_are_the_measured_ones(self):
        nights = json.loads((Path(wp.__file__).parent.parent / "docs/analysis/us-overnight/deep-limits.json").read_text())["nights"]
        text = "\n".join(wp.surge_section(3.4))
        self.assertEqual(nights["≥3%"]["days"], 21)
        for depth, name in (("0", "寄付きで買う"), ("1", "終値の−1%の指値"), ("3", "終値の−3%の指値"), ("5", "終値の−5%の指値")):
            d = nights["≥3%"]["depths"][depth]
            self.assertIn(f"| {name} | {d['filled_pct']:.0f}% | −{-d['mean_pct']:.2f}% | {d['stop_pct']:.0f}% |", text)

    def test_results_after_the_close_hold_a_stock_back_in_the_evening(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        news = lambda at, title: [dict(title=title, published_at=f"2026-12-17T{at}:00+09:00")]
        entries = [dict(row("10000", "buy", 1000.0, met), disclosures=news("15:30", "2027年3月期 第3四半期決算短信〔日本基準〕（連結）")),
                   dict(row("20000", "buy", 1000.0, met), disclosures=news("14:00", "2027年3月期 第3四半期決算短信〔日本基準〕（連結）")),
                   dict(row("30000", "buy", 1000.0, met), disclosures=news("16:00", "（訂正）決算短信の一部訂正"))]
        rows = wp.build(dict(date="2026-12-17", watchlist=dict(slots_free=3, entries=entries)), [],
                        {c: bars([1000.0] * 61, low_gap=0.015) for c in ("10000", "20000", "30000")}, None, lambda code: None)
        self.assertEqual([r["code"] for r in rows if wp.is_candidate(r)], ["20000", "30000"])
        self.assertIn("見送り（決算の直後）", "\n".join(wp.lines("2026-12-17", rows, 3)))

    def test_selling_terms_changed_after_the_check_are_used(self):
        path = Path(tempfile.mkdtemp()) / "w.json"
        path.write_text(json.dumps(dict(rules={}, entries=[dict(
            code="10000", name="N", added_on="2026-12-01", buy=dict(below_sma=20), cancel=dict(until="2027-01-29"),
            plan=dict(target_pct=1.0, stop_pct=-3.0, max_sessions=1))])))
        report = dict(watchlist=dict(slots_free=1, entries=[row("10000", "buy", 1000.0, [])]))
        found = wp.current_rows(report, path, {}, date(2026, 12, 17))
        self.assertEqual((found[0]["plan"]["target_pct"], found[0]["plan"]["max_sessions"], found[0]["status"]), (1.0, 1, "buy"))

    def test_an_entry_added_after_the_close_is_on_the_next_sessions_page(self):
        path = Path(tempfile.mkdtemp()) / "w.json"
        path.write_text(json.dumps(dict(rules={}, entries=[dict(
            code="10000", name="N", added_on="2026-12-26", buy=dict(below_sma=20), cancel=dict(until="2027-01-29"),
            plan=dict(stop_pct=-8.0, max_sessions=60))])))
        report = dict(watchlist=dict(slots_free=1, entries=[]))
        history = {"10000": [(date(2026, 12, 25) - timedelta(days=k), 1000.0, 1000.0, 1000.0, 1000.0, 1000.0) for k in range(30, -1, -1)]}
        self.assertEqual(wp.current_rows(report, path, history, date(2026, 12, 25)), [])  # a page of that close alone
        found = wp.current_rows(report, path, history, date(2026, 12, 25), until=date(2026, 12, 28))
        self.assertEqual([r["code"] for r in found], ["10000"])

    def test_waiting_for_a_rise_still_has_a_limit(self):
        report = dict(watchlist=dict(slots_free=3, entries=[
            row("10000", "wait", 1000.0, [dict(key="above_sma", label="20日平均", met=False)])]))
        rows = wp.build(report, [dict(code="10000", buy=dict(above_sma=20))],
                        {"10000": bars([1000.0] * 61, low_gap=0.015)})
        self.assertIn("| 待つ | 1,000円 | 990円（−1.0%） |", "\n".join(wp.body(rows)))


class PublishTest(TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        folder = self.repo / "data/watch"
        folder.mkdir(parents=True)
        (folder / "doc.json").write_text(json.dumps(dict(doc_id="d", node="n", url="u")))
        (folder / "2026-12-17-doc.md").write_text("本文")
        self.calls = []

    def runner(self, out):
        def run(args, **kwargs):
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 0, out, "")
        return run

    def test_copied_once(self):
        pub.claude_binary = lambda: "claude"
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=5")))
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=6")))
        self.assertEqual(len(self.calls), 1)
        args = self.calls[0]
        self.assertIn("mcp__claude_ai_Claude_Docs__update", args)
        self.assertIn("Bash", args[args.index("--disallowedTools"):])
        self.assertIn("data/watch/2026-12-17-part-1.html", args[2])
        self.assertEqual((self.repo / "data/watch/2026-12-17-part-1.html").read_text(), "<p>本文</p>\n")

    def test_html_has_fills_and_merged_cells(self):
        text = ("**夕方版** S&P\n\n- **a** b\n- c\n\n## 買い候補の銘柄と指値\n\n"
                "| 順 | 銘柄 | 買いの指値（終値から） | 損切りの逆指値（買値から） |\n| --- | --- | ---: | --- |\n"
                "| 1 | A | x | p |\n| 1 | A | **y** | p |\n| 2 | B | z | p |\n\n1. one\n2. two\n")
        self.assertEqual(pub.to_html(text).splitlines(), [
            "<p><strong>夕方版</strong> S&amp;P</p>", "<ul>", "<li><strong>a</strong> b</li>", "<li>c</li>", "</ul>",
            "<h2>買い候補の銘柄と指値</h2>", "<table>",
            f'<tr><th style="background-color:{pub.PLAIN}">順</th><th style="background-color:{pub.PLAIN}">銘柄</th>'
            f'<th style="background-color:{pub.BUY}">買いの指値（終値から）</th>'
            f'<th style="background-color:{pub.SELL}">損切りの逆指値（買値から）</th></tr>',
            '<tr><td rowspan="2">1</td><td rowspan="2">A</td><td style="text-align:right">x</td><td>p</td></tr>',
            '<tr><td style="text-align:right"><strong>y</strong></td><td>p</td></tr>',
            '<tr><td>2</td><td>B</td><td style="text-align:right">z</td><td>p</td></tr>', "</table>",
            "<ol>", "<li>one</li>", "<li>two</li>", "</ol>"])

    def test_wide_tables_become_widgets(self):
        text = ("前文\n\n## 買い候補の銘柄と指値\n\n| 銘柄 | 買いの指値<br>（終値から） | 損切り |\n| --- | --- | --- |\n"
                "| **1 A'社**<br>1円 | a | p |\n| **1 A'社**<br>1円 | **b** | q |\n| 2 B | c | r |\n\n"
                "| 銘柄 | 参考 |\n| --- | --- |\n| C | d<br>e |\n")
        parts = pub.page_parts(text, "2026-12-17", {"買い候補の銘柄と指値": "w1"})
        self.assertEqual([p[0] for p in parts], ["html", "widget", "html"])
        self.assertEqual(parts[0][1], "<p>前文</p>\n<h2>買い候補の銘柄と指値</h2>\n")
        self.assertIn("<td>d<br>e</td>", parts[2][1])  # the section's second table stays a Docs table
        code = parts[1][2]
        self.assertEqual(parts[1][1], "w1")
        self.assertIn("width:'24%'", code)
        self.assertIn("{s:1, c:'grb', r:'銘柄|買いの指値<br>（終値から）|損切り'},", code)
        self.assertIn("{s:2, r:'**1 A\\'社**<br>1円|a|p'},\n{s:0, r:'**b**|q'},\n{s:1, r:'2 B|c|r'}\n", code)
        self.assertIn("2026-12-17 の終値から計算", code)
        self.assertLess(max(map(len, code.splitlines())), 1500)  # the agent's Read cuts long lines
        self.assertEqual([p[0] for p in pub.page_parts(text, "2026-12-17", None)], ["html"])  # none named: Docs tables

    def test_prompt_names_every_part_in_order(self):
        (self.repo / "data/watch/doc.json").write_text(json.dumps(dict(doc_id="d", node="n", widgets={"表": "w1"})))
        (self.repo / "data/watch/2026-12-17-doc.md").write_text("## 表\n\n| 銘柄 | x |\n| --- | --- |\n| A | 1 |\n\n後")
        pub.claude_binary = lambda: "claude"
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=5")))
        text = self.calls[0][2]
        self.assertIn("2026-12-17-part-2.jsx → id w1", text)
        self.assertLess(text.index("part-1.html の中身"), text.index("node/w1"))
        self.assertLess(text.index("node/w1"), text.index("part-3.html の中身"))

    def test_html_links(self):
        self.assertEqual(pub.inline("確認済み・[a.com](<https://a.com/x_(y)?p=1&q=2>)・[b](https://b.jp/)"),
                         '確認済み・<a href="https://a.com/x_(y)?p=1&amp;q=2">a.com</a>・<a href="https://b.jp/">b</a>')

    def alert_page(self, made, last, extra="後"):
        return (f"**朝版** ／ 更新 2026-12-17 {made} JST\n\n## 開示の警告\n\n| 状態 | 内容 |\n| --- | --- |\n"
                f"| なし | 重要な開示はありません |\n| 最後の確認 | 2026-12-17 {last} |\n"
                "| この後の確認 | 2026-12-17 14:30 |\n\n本文\n\n## 表\n\n| 銘柄 | x |\n| --- | --- |\n| A | 1 |\n\n" + extra)

    def test_only_the_warning_and_the_update_time_are_written_when_nothing_else_changed(self):
        (self.repo / "data/watch/doc.json").write_text(json.dumps(dict(
            doc_id="d", node="n", widgets={"開示の警告": "wa", "表": "wt"})))
        page = self.repo / "data/watch/2026-12-17-doc.md"
        pub.claude_binary = lambda: "claude"
        page.write_text(self.alert_page("07:01", "07:00"))
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=5")))
        self.assertIn("part-4.jsx → id wt", self.calls[-1][2])  # the first copy writes the whole page
        page.write_text(self.alert_page("12:01", "12:00"))
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED")))
        text = self.calls[-1][2]
        self.assertIn("一部だけ", text)
        self.assertIn("data/watch/2026-12-17-part-alert.jsx", text)
        self.assertIn("「朝版 ／ 更新 2026-12-17 07:01 JST」", text)
        self.assertNotIn("wt", text)
        folder = self.repo / "data/watch"
        self.assertIn("t:'12/17 12:00'", (folder / "2026-12-17-part-alert.jsx").read_text())
        self.assertEqual((folder / "2026-12-17-part-stamp.html").read_text(),
                         "<p><strong>朝版</strong> ／ 更新 2026-12-17 12:01 JST</p>\n")
        self.assertIn("12:01", json.loads((folder / "published.json").read_text())["stamp"])
        page.write_text(self.alert_page("14:31", "14:30", extra="変わった"))  # another part changed: the whole page
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=7")))
        self.assertIn("part-4.jsx → id wt", self.calls[-1][2])
        self.assertEqual(len(self.calls), 3)

    def test_a_failed_warning_write_falls_back_to_the_whole_page(self):
        (self.repo / "data/watch/doc.json").write_text(json.dumps(dict(doc_id="d", node="n", widgets={"開示の警告": "wa"})))
        page = self.repo / "data/watch/2026-12-17-doc.md"
        pub.claude_binary = lambda: "claude"
        page.write_text(self.alert_page("07:01", "07:00"))
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=5")))
        page.write_text(self.alert_page("12:01", "12:00"))
        outs = iter(["FAILED stale", "PUBLISHED rev=6"])
        def run(args, **kwargs):
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 0, next(outs), "")
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, run))
        self.assertIn("一部だけ", self.calls[1][2])
        self.assertIn("part-1.html の中身", self.calls[2][2])

    def test_another_day_or_an_old_record_writes_the_whole_page(self):
        (self.repo / "data/watch/doc.json").write_text(json.dumps(dict(doc_id="d", node="n", widgets={"開示の警告": "wa"})))
        (self.repo / "data/watch/2026-12-17-doc.md").write_text(self.alert_page("12:01", "12:00"))
        (self.repo / "data/watch/published.json").write_text(json.dumps(dict(day="2026-12-17", sha256="x")))
        pub.claude_binary = lambda: "claude"
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=5")))
        self.assertIn("part-1.html の中身", self.calls[-1][2])

    def test_failure_is_retried(self):
        pub.claude_binary = lambda: "claude"
        self.assertFalse(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("FAILED guard")))
        self.assertFalse((self.repo / "data/watch/published.json").exists())


class TypeTextTest(TestCase):
    def test_down_types_bold_and_a_plain(self):
        from stockpilot import watch_page as wp

        self.assertEqual(wp.type_text(dict(types=["A", "E"])), "**下がる型 E 赤字**")
        self.assertEqual(wp.type_text(dict(types=["A"])), "上がる型 A（3日では差なし）")
        self.assertEqual(wp.type_text(dict(types=[])), "")
        self.assertEqual(wp.type_text({}), "")
