import json
import tempfile
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import TestCase

from stockpilot import holdings as book
from stockpilot.market import JAPAN, PriceSnapshot

D = Decimal
BUY, DAY = date(2026, 12, 9), date(2026, 12, 11)
NOW = datetime.combine(DAY, time(18), JAPAN.timezone)


def snap(close, adjusted=None, open_=None, high=None):
    adjusted = close if adjusted is None else adjusted
    return PriceSnapshot(D(close), D(adjusted), D(1), D(open_ if open_ is not None else adjusted),
                         None if high is None else D(high))


class Source:
    def __init__(self, prices):
        self.prices, self.calls = prices, []

    def calendar(self, start, end):
        days = {date(2026, 12, d): date(2026, 12, d).weekday() < 5 for d in range(1, 32)}
        return {d: t for d, t in days.items() if start <= d <= end}

    def price_snapshot(self, day):
        self.calls.append(day)
        return self.prices.get(day, {})


def tdnet_page(rows):
    """Fake ``fetch`` for company_news.tdnet: one page per day."""
    def fetch(url):
        day = url.rsplit("_", 1)[1][:8]
        cells = "".join(
            f'<tr><td class="kjTime">{t}</td><td class="kjCode">{c}</td><td class="kjName">x</td>'
            f'<td class="kjTitle"><a href="{pid}.pdf">{title}</a></td><td class="kjHistroy"></td></tr>'
            for d, t, c, pid, title in rows if d == day)
        return (f'<html><body><div>{day[:4]}年{day[4:6]}月{day[6:]}日に開示された情報</div>'
                f'<table>{cells}</table></body></html>').encode()
    return fetch


class HoldingsTest(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.file = self.dir / "holdings.json"
        positions = [
            book.Position("19610", 20, BUY, D("2500"), "三機工業", ["上方修正"], ["下方修正"]),
            book.Position("81540", 10, BUY, None, "加賀電子"),
            book.Position("23310", 38, BUY, D("1500"), "ALSOK", sold_on=date(2026, 12, 10), sold_price=D("1400"))]
        book.save(self.file, dict(book.DEFAULT_RULES), positions)
        self.prices = {
            BUY: {"19610": snap(2500), "81540": snap(5000, open_=5000), "13060": snap(3000, open_=3000)},
            DAY: {"19610": snap(2000), "81540": snap(5250), "13060": snap(3030)}}

    def run_check(self, rows=(), day=DAY, now=NOW, earnings=None, market=None):
        return book.check(Source(self.prices), self.file, self.dir / "reports", day, now, tdnet_page(rows),
                          earnings_for=earnings or (lambda code: None), market_for=market or (lambda: (None, [])))

    def test_the_automatic_top20_and_the_picks(self):
        from stockpilot import daily_picks
        from tests.test_daily_picks import screen
        report = self.run_check()
        self.assertNotIn("top20", report)
        self.assertTrue(any("自動の上位20" in m for m in report["missing"]))
        held = {p.code for p in book.load(self.file)[1] if p.sold_on is None}
        daily_picks.save(self.dir / "reports", DAY, screen([*sorted(held)[:1], "99990", "99980"]))
        report = self.run_check()
        self.assertEqual(report["top20"]["entries"][0]["tag"], "held")
        self.assertEqual(report["top20"]["picks"], [])  # the top 20 is a reference: only watched stocks are bought
        text = (self.dir / "reports" / f"{DAY}.md").read_text()
        self.assertIn("## 自動の上位20", text)
        self.assertIn("「今日のまとめ」だけを見る", text)
        row = lambda code, first: dict(code=code, name="N", status="buy", reasons=[first], plan=dict(stop_pct=-3.0), breaks=[],
                                       cancel=[], disclosures=[], conditions=[], size=None, close=1000.0)
        report["watchlist"] = dict(entries=[row("99990", "自動：x"), row("99980", "自動：y"), row("99970", "自分で")])
        told = [a for a in book.action_lines(report) if "終値の条件" in a]
        self.assertEqual(len(told), 2)  # the automatic ones share one line
        self.assertIn("自動の銘柄のうち2銘柄", told[1])

    def test_closed_trades_win_rate_against_the_etf(self):
        sold = date(2026, 12, 10)
        self.prices[sold] = {"13060": snap(3010, open_=3015)}
        book.save(self.file, dict(book.DEFAULT_RULES), [
            book.Position("23310", 38, BUY, D("1500"), "ALSOK", sold_on=sold, sold_price=D("1400")),
            book.Position("35430", 34, BUY, D("3000"), "コメダ", sold_on=sold, sold_price=D("3150")),
            book.Position("19610", 20, BUY, D("2500"), "三機工業")])
        done = self.run_check()["trades"]
        self.assertEqual(done["count"], 2)
        self.assertEqual([t["return_pct"] for t in done["trades"]], [-6.67, 5.0])
        # ETF: bought at 3,000 (the purchase day's open) and sold at 3,015 (the sale day's open).
        self.assertEqual(done["trades"][0]["etf_pct"], 0.5)
        self.assertEqual((done["win_rate"], done["avg_win_pct"], done["avg_loss_pct"], done["worst_pct"]),
                         (50, 5.0, -6.67, -6.67))
        self.assertEqual(done["profit_yen"], -3800 + 5100)
        self.assertEqual((done["etf_win_rate"], done["beat_etf_rate"]), (100, 50))
        self.assertIn("plan-test", done["note"])
        text = (self.dir / "reports" / f"{DAY}.md").read_text(encoding="utf-8")
        self.assertIn("## 売り終わった取引（目標：勝率60%前後", text)
        self.assertIn("- 2件：勝率 50%、平均の勝ち +5.00%、平均の負け -6.67%", text)
        self.assertIn("ALSOK（2331、2026-12-09→2026-12-10）：-6.67%（ETF +0.50%）、-3,800円、条件を確かめられない売り", text)

    def test_purchases_sold_together_are_one_trade_and_plan_sales_are_told_apart(self):
        first, second, sold = date(2026, 12, 8), BUY, date(2026, 12, 10)
        plan = dict(target_pct=10, stop_pct=-8, max_sessions=20)
        self.prices[first] = {"13060": snap(3000, open_=3000), "23310": snap(1500), "35430": snap(3000)}
        self.prices[BUY].update({"23310": snap(1380), "35430": snap(3000)})  # the closes before the sale
        self.prices[sold] = {"13060": snap(3000, open_=3000)}
        book.save(self.file, dict(book.DEFAULT_RULES), [
            book.Position("23310", 10, first, D("1500"), "ALSOK", sold_on=sold, sold_price=D("1400"), plan=plan),
            book.Position("35430", 10, first, D("3000"), "コメダ", sold_on=sold, sold_price=D("3150"), plan=plan),
            book.Position("35430", 20, second, D("3300"), "コメダ", sold_on=sold, sold_price=D("3150"), plan=plan)])
        done = self.run_check()["trades"]
        self.assertEqual([(t["code"], t["purchases"], t["exit"], t["profit_yen"]) for t in done["trades"]],
                         [("23310", 1, "plan", -1000), ("35430", 2, "other", 1500 - 3000)])  # -8% met / -9.1% on one only
        self.assertEqual(done["by_exit"]["plan"]["count"], 1)

    def test_actions_are_printed_once(self):
        rules, positions = book.load(self.file)
        positions[0].plan = dict(target_pct=10, stop_pct=-8, max_sessions=20)
        book.save(self.file, rules, positions)
        report = self.run_check()
        text = (self.dir / "reports" / f"{DAY}.md").read_text(encoding="utf-8")
        self.assertIn("## 対応が必要", text)
        self.assertIn("買った理由が崩れる条件：下方修正", text)
        first = book.pending_alerts(self.dir / "reports")
        self.assertEqual(first, book.action_lines(report))
        self.assertIn("損切りの条件に到達。次の寄付きで売る", first[0])
        self.assertEqual(book.pending_alerts(self.dir / "reports"), [])
        (self.dir / "reports" / "check-failed").write_text("2026-12-14")
        self.assertIn("2026-12-14", book.pending_alerts(self.dir / "reports")[0])
        self.assertEqual(book.pending_alerts(self.dir / "reports"), [])
        # The morning: last night's US session and the actions of the evening check, notified once.
        from tests.test_market_view import fred
        from stockpilot.market import JAPAN
        nights = [DAY - timedelta(days=k) for k in range(10, -1, -1)]
        values = {k: [(d, 100 + i) for i, d in enumerate(nights)] for k in ("SP500", "NASDAQCOM", "VIXCLS", "DEXJPUS")}
        morning = DAY + timedelta(days=1)
        at = datetime.combine(morning, time(8), JAPAN.timezone)
        # Only the previous session's check counts: an older one is not shown as today's orders.
        lines = book.preopen(self.dir / "reports", morning, at, fred(values), DAY + timedelta(days=-1))
        self.assertNotIn(f"- {first[0]}", lines)
        self.assertTrue(any("寄付きの注文を判定できない" in line for line in lines))
        lines = book.preopen(self.dir / "reports", morning, at, fred(values), DAY)
        self.assertIn(f"- {first[0]}", lines)
        self.assertTrue((self.dir / "reports" / f"{morning}-preopen.md").exists())
        alerts = book.pending_alerts(self.dir / "reports")
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].startswith("寄付前：米国 S&P 500 +"))
        self.assertEqual(book.pending_alerts(self.dir / "reports"), [])

    def test_returns_rules_and_topix(self):
        report = self.run_check()
        rows = {r["code"]: r for r in report["positions"]}
        self.assertNotIn("23310", rows)  # sold
        self.assertEqual(rows["19610"]["return_pct"], -20.0)
        self.assertEqual(rows["19610"]["topix_pct"], 1.0)
        self.assertEqual(rows["19610"]["excess_pct"], -21.0)
        self.assertIn("sell_rule", rows["19610"]["alerts"])
        self.assertEqual(rows["81540"]["entry_basis"], "open_estimate")
        self.assertEqual(rows["81540"]["return_pct"], 5.0)
        self.assertEqual(rows["81540"]["alerts"], ["plan_missing"])
        self.assertEqual(rows["19610"]["sessions_held"], 3)
        self.assertEqual(report["total"]["value_yen"], 2000 * 20 + 5250 * 10)
        self.assertEqual(report["total"]["return_pct"], round((92500 / 100000 - 1) * 100, 2))
        self.assertTrue((self.dir / "reports" / f"{DAY}.md").read_text().startswith("# 保有銘柄の確認"))
        self.assertEqual(len(report["closed"]), 1)

    def test_review_rule_and_split_adjusted_fill(self):
        # A 1:2 split after purchase: the old close 2500 is 1250 on today's basis; the fill 2400 becomes 1200.
        self.prices[BUY]["19610"] = snap(2500, adjusted=1250)
        self.prices[DAY]["19610"] = snap(1000)
        row = next(r for r in self.run_check()["positions"] if r["code"] == "19610")
        self.assertEqual(row["entry_adjusted"], 1250.0)
        self.assertEqual(row["return_pct"], -20.0)
        self.prices[DAY]["19610"] = snap(1050)
        row = next(r for r in self.run_check()["positions"] if r["code"] == "19610")
        self.assertIn("review_rule", row["alerts"])

    def test_disclosures_are_reported_once_and_tagged(self):
        rows = [("20261210", "15:30", "19610", "111", "業績予想の修正に関するお知らせ"),
                ("20261210", "15:30", "99990", "112", "他社の開示"),
                ("20261211", "15:00", "19610", "113", "自己株式の取得状況に関するお知らせ"),
                ("20261211", "19:00", "19610", "114", "取引時間後の開示")]
        first = self.run_check(rows, day=date(2026, 12, 10),
                               now=datetime.combine(date(2026, 12, 10), time(18), JAPAN.timezone))
        sanki = next(r for r in first["positions"] if r["code"] == "19610")
        self.assertEqual([n["id"] for n in sanki["disclosures"]], ["tdnet:111"])
        self.assertIn("disclosure_to_read", sanki["alerts"])
        second = self.run_check(rows)
        sanki = next(r for r in second["positions"] if r["code"] == "19610")
        self.assertEqual([n["id"] for n in sanki["disclosures"]], ["tdnet:113"])  # 19:00 is after the check
        self.assertIn("new_disclosure", sanki["alerts"])

    def test_weekend_disclosures_are_read_on_monday(self):
        monday = date(2026, 12, 14)
        self.prices[monday] = self.prices[DAY]
        rows = [("20261212", "10:00", "19610", "121", "業績予想の修正に関するお知らせ"),
                ("20261213", "15:00", "81540", "122", "お知らせ")]
        self.run_check(rows)
        report = self.run_check(rows, day=monday, now=datetime.combine(monday, time(18), JAPAN.timezone))
        found = {r["code"]: [n["id"] for n in r["disclosures"]] for r in report["positions"]}
        self.assertEqual((found["19610"], found["81540"]), (["tdnet:121"], ["tdnet:122"]))
        self.assertEqual(report["disclosures_read"]["start"], "2026-12-11")
        self.assertIn("開示の確認：2026-12-11〜2026-12-14", "\n".join(book.summary_lines(report)))

    def test_milestone_and_earnings_flags(self):
        rules, positions = book.load(self.file)
        rules["milestones"] = [4]
        book.save(self.file, rules, positions)
        report = self.run_check(earnings=lambda code: dict(estimated_date=date(2026, 12, 15), basis="x"))
        row = report["positions"][0]
        self.assertEqual(row["next_milestone"], dict(sessions=4, sessions_until=1, due=True))
        self.assertIn("milestone_4", row["alerts"])
        self.assertIn("earnings_soon", row["alerts"])

    def test_milestone_score_is_fixed_on_the_first_day_it_is_reached(self):
        rules, positions = book.load(self.file)
        rules["milestones"] = [2, 3]
        book.save(self.file, rules, positions)
        mid = date(2026, 12, 10)
        self.prices[mid] = {"19610": snap(2600), "81540": snap(5000), "13060": snap(3000)}
        self.run_check(day=mid, now=datetime.combine(mid, time(18), JAPAN.timezone))
        report = self.run_check()   # 12/11: price fell, the 2-session score must not move
        sanki = next(s for s in report["scorecard"]["milestones"] if s["code"] == "19610")
        self.assertEqual(sanki["2"], dict(checked_on=str(mid), sessions_held=2, return_pct=4.0, excess_pct=4.0))
        self.assertEqual(sanki["3"]["excess_pct"], -21.0)
        self.assertIn("最初の点検の前", report["scorecard"]["verdict"]["status"])
        text = (self.dir / "reports" / f"{DAY}.md").read_text()
        self.assertIn("2営業日 4.0pt", text)
        self.assertIn("exit-rules-v1.1", text)
        self.assertIn("「−15% で見直す」は検証していない", text)

    def test_verdict_needs_enough_positions_and_dates(self):
        def scores(gaps, dates):
            return [dict(code=str(n), bought_on=f"2027-01-{n % dates + 1:02d}", **{"20": dict(excess_pct=g)})
                    for n, g in enumerate(gaps)]
        self.assertIn("最初の点検の前", book.verdict(scores([1.0] * 20, 9))["status"])
        good = book.verdict(scores([1.0] * 12 + [-0.5] * 8, 10))
        self.assertEqual((good["beat_share"], good["mean_excess_pct"]), (0.6, 0.4))
        self.assertEqual(good["status"], "最初の点検：ETF を上回った")
        self.assertIn("認定しない", good["note"])
        self.assertEqual(book.verdict(scores([1.0] * 11 + [-0.5] * 9, 10))["status"],
                         "最初の点検：ETF を上回れなかった")

    def test_a_sold_purchase_is_still_scored_as_if_held(self):
        # ALSOK (bought 12/9 at 1500, sold 12/10 at 1400) keeps its selection row at today's price.
        self.prices[BUY]["23310"] = snap(1500)
        self.prices[DAY]["23310"] = snap(1650)
        report = self.run_check()
        alsok = next(r for r in report["selection"] if r["code"] == "23310")
        self.assertEqual(alsok["sold_on"], "2026-12-10")
        self.assertEqual(alsok["return_pct"], 10.0)
        self.assertNotIn("23310", {r["code"] for r in report["positions"]})

    def test_account_compares_yen_over_the_same_days(self):
        sold = date(2026, 12, 10)
        self.prices[sold] = {"13060": snap(3010, open_=3015)}
        acct = self.run_check()["account"]
        mine = (2000 - 2500) * 20 + (5250 - 5000) * 10 + (1400 - 1500) * 38
        bench = 50000 * 0.01 + 50000 * 0.01 + 57000 * 0.005  # ALSOK's yen leave the ETF on the sale day
        self.assertEqual((acct["profit_yen"], acct["etf_profit_yen"]), (mine, round(bench)))
        self.assertEqual(acct["excess_yen"], round(mine - bench))
        self.assertEqual((acct["realized_yen"], acct["open_cost_yen"], acct["peak_yen"]), (-3800, 100000, 157000))

    def test_money_sold_and_invested_again_is_not_new_capital(self):
        lot = lambda n: dict(bought_on=f"2027-{n:02d}-01", sold_on=f"2027-{n + 1:02d}-01", cost_yen=1_000_000,
                             profit_yen=20_000, etf_profit_yen=7_500)
        acct = book.account([], [], [lot(n) for n in range(1, 12)], [])
        self.assertEqual((acct["peak_yen"], acct["profit_yen"], acct["excess_yen"]), (1_000_000, 220_000, 137_500))
        self.assertEqual((acct["profit_pct_of_peak"], acct["etf_pct_of_peak"]), (22.0, 8.25))

    def test_dividends_and_etf_distributions_count_on_both_sides(self):
        from stockpilot import etf
        report = book.check(Source(self.prices), self.file, self.dir / "reports", DAY, NOW, tdnet_page(()),
                            earnings_for=lambda code: None,
                            dividends_for=lambda code: {date(2026, 12, 10): D(50)} if code == "19610" else {})
        sanki = next(r for r in report["positions"] if r["code"] == "19610")
        self.assertEqual(sanki["dividend_yen"], 50 * 20)
        self.assertEqual(sanki["total_return_pct"], round(-20.0 + 1000 / 50000 * 100, 2))
        self.assertEqual(sanki["topix_total_pct"], 1.0)          # no ETF ex-date between 12/9 and 12/11
        events = {date(2026, 12, 10): D(30)}
        self.assertEqual(etf.paid_between(events, BUY, DAY), D(30))
        self.assertEqual(etf.paid_between(events, date(2026, 12, 10), DAY), D(0))   # bought on the ex-date

    def test_only_gaps_about_held_companies_are_kept(self):
        self.assertFalse(book.relevant_gap("72010 08:59 更新・削除または原本未確認", {"1961"}))
        self.assertTrue(book.relevant_gap("19610 08:59 更新・削除または原本未確認", {"1961"}))
        self.assertTrue(book.relevant_gap("https://www.release.tdnet.info/...: timed out", {"1961"}))

    def test_swing_exit_plan_is_judged_on_the_close(self):
        rules, positions = book.load(self.file)
        positions[0].plan = dict(target_pct=8, stop_pct=-5, max_sessions=4, set_on="2026-12-09")
        positions[1].plan = dict(target_pct=5, stop_pct=-5, max_sessions=3)
        book.save(self.file, rules, positions)
        rows = {r["code"]: r for r in self.run_check()["positions"]}
        sanki, kaga = rows["19610"], rows["81540"]
        self.assertIn("plan_stop", sanki["alerts"])  # -20% <= -5%
        self.assertIn("plan_time_soon", sanki["alerts"])  # 3 of 4 sessions
        self.assertEqual(sanki["sessions_left"], 1)
        self.assertIn("plan_target", kaga["alerts"])  # +5% >= +5%
        self.assertIn("plan_time", kaga["alerts"])  # 3 of 3 sessions
        self.assertNotIn("plan_missing", kaga["alerts"])
        text = (self.dir / "reports" / f"{DAY}.md").read_text()
        self.assertIn("損切りの条件に到達", text)
        self.assertIn("+8%で利益確定", text)
        self.assertIn("検証していない", text)

    def test_limit_take_profit_is_judged_on_the_high(self):
        plan = dict(target_pct=5, stop_pct=-5, max_sessions=20, target_limit=True)
        self.assertEqual(book.plan_alerts(plan, 2.0, 1, 0, 5.1), ["plan_target_limit"])
        self.assertEqual(book.plan_alerts(plan, 6.0, 1, 0, 4.9), [])  # the close alone does not count
        self.assertEqual(book.plan_alerts(plan, 6.0, 1, 0, None), [])
        self.assertEqual(book.plan_alerts(dict(plan, target_limit=None) | dict(target_pct=5), 6.0, 1, 0, 4.0),
                         ["plan_target"])
        position = book.Position.from_json(dict(code="5857", shares=100, bought_on="2026-12-16", price="3375",
                                                plan=plan))
        self.assertEqual(book.limit_price(position), 3543.8)
        self.assertEqual(book.Position.from_json(position.to_json()).plan["target_limit"], True)
        for bad in (dict(target_limit=True, stop_pct=-5), dict(target_pct=5, target_limit="yes")):
            with self.assertRaises(ValueError):
                book.Position.from_json(dict(code="5857", shares=1, bought_on="2026-12-16", plan=bad))
        # A sale at the limit follows the plan, even on the purchase day.
        sold = book.Position.from_json(dict(code="5857", shares=100, bought_on="2026-12-16", price="3375",
                                            sold_on="2026-12-16", sold_price="3544", plan=plan))
        self.assertEqual(book.exit_kind(sold, [date(2026, 12, 16)], None, None), "plan")
        early = book.Position.from_json(dict(code="5857", shares=100, bought_on="2026-12-16", price="3375",
                                             sold_on="2026-12-16", sold_price="3460", plan=plan))
        self.assertEqual(book.exit_kind(early, [date(2026, 12, 16)], None, None), "other")

    def test_stop_order_and_close_deadline(self):
        plan = dict(target_pct=3, target_limit=True, stop_pct=-5, stop_order=True, max_sessions=3, exit_close=True)
        self.assertEqual(book.plan_alerts(plan, -6.0, 1, 0, 0.0, -4.0), [])  # the close alone does not count
        self.assertEqual(book.plan_alerts(plan, 0.0, 1, 0, 1.0, -5.2), ["plan_stop_order"])
        self.assertEqual(book.plan_alerts(plan, 0.0, 2, 0, 1.0, -1.0), ["plan_time_tomorrow"])
        self.assertEqual(book.plan_alerts(plan, 0.0, 3, 0, 1.0, -1.0), ["plan_time_close"])
        self.assertEqual(book.plan_alerts(plan, 0.0, 4, 0, 1.0, -1.0), ["plan_time"])
        for bad in (dict(stop_order=True, max_sessions=3), dict(stop_pct=-5, exit_close=True), dict(stop_pct=-5, stop_order=1)):
            with self.assertRaises(ValueError):
                book.Position.from_json(dict(code="8020", shares=1, bought_on="2026-12-17", plan=bad))
        row = dict(code="8020", shares=100, bought_on="2026-12-17", price="2500", plan=plan)
        self.assertEqual(book.stop_price(book.Position.from_json(row)), 2375.0)
        days = [date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 21)]
        stopped = book.Position.from_json(row | dict(sold_on="2026-12-18", sold_price="2370"))
        self.assertEqual(book.exit_kind(stopped, days, None, None), "plan")
        deadline = book.Position.from_json(row | dict(sold_on="2026-12-21", sold_price="2510"))
        self.assertEqual(book.exit_kind(deadline, days, None, None), "plan")
        early = book.Position.from_json(row | dict(sold_on="2026-12-18", sold_price="2510"))
        self.assertEqual(book.exit_kind(early, days, None, None), "unknown")  # no close to judge on

    def test_limit_take_profit_in_the_check(self):
        rules, positions = book.load(self.file)
        positions[1].plan = dict(target_pct=8, stop_pct=-5, max_sessions=20, target_limit=True)
        book.save(self.file, rules, positions)
        code = positions[1].code
        close = self.prices[DAY][code]
        self.prices[DAY][code] = snap(close.close, close.adjusted_close, close.adjusted_open,
                                      high=close.adjusted_close * D("1.2"))
        row = next(r for r in self.run_check()["positions"] if r["code"] == code)
        self.assertIn("plan_target_limit", row["alerts"])
        self.assertNotIn("plan_target", row["alerts"])
        text = (self.dir / "reports" / f"{DAY}.md").read_text()
        self.assertIn("+8%の指値", text)
        self.assertIn("指値の売りが約定したか確かめ", "\n".join(book.action_lines(self.run_check())))

    def test_plan_values_are_checked(self):
        row = dict(code="1961", shares=1, bought_on="2026-12-09")
        for plan in (dict(target_pct=-1), dict(stop_pct=3), dict(max_sessions=0), dict(max_sessions=2.5),
                     dict(trail_pct=5)):
            with self.assertRaises(ValueError):
                book.Position.from_json(row | dict(plan=plan))
        position = book.Position.from_json(row | dict(plan=dict(target_pct=8, stop_pct=None)))
        self.assertEqual(position.plan, dict(target_pct=8))
        self.assertEqual(book.Position.from_json(position.to_json()).plan, dict(target_pct=8))

    def test_refuses_before_prices_and_bad_input(self):
        with self.assertRaises(ValueError):
            self.run_check(now=datetime.combine(DAY, time(12), JAPAN.timezone))
        with self.assertRaises(ValueError):
            book.Position.from_json(dict(code="1961", shares=0, bought_on="2026-12-09"))
        self.file.write_text(json.dumps(dict(rules=dict(review_pct=-25, sell_pct=-20), positions=[])))
        with self.assertRaises(ValueError):
            book.load(self.file)


class HoldingsCliTest(TestCase):
    def test_add_fill_sell(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from stockpilot.__main__ import main as cli
        def main(args):
            with patch("sys.argv", ["stockpilot", *args]):
                return cli()
        folder = Path(tempfile.mkdtemp())
        path = str(folder / "h.json")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["holdings", "add", "--file", path, "--code", "1961", "--shares", "20",
                                   "--date", "2026-12-09", "--name", "三機工業", "--reason", "上方修正",
                                   "--target-pct", "8", "--stop-pct", "-5", "--max-sessions", "15"]), 0)
            self.assertEqual(main(["holdings", "fill", "--file", path, "--code", "1961", "--price", "2518"]), 0)
            self.assertEqual(main(["holdings", "sell", "--file", path, "--code", "19610", "--price", "2700",
                                   "--date", "2026-12-20"]), 0)
        _, positions = book.load(path)
        self.assertEqual((positions[0].code, positions[0].price, positions[0].sold_price, positions[0].sold_on),
                         ("19610", D("2518"), D("2700"), date(2026, 12, 20)))
        self.assertEqual(positions[0].plan, dict(target_pct=8.0, stop_pct=-5.0, max_sessions=15, set_on="2026-12-09"))

    def test_preopen_reaches_the_market_data(self):
        # A function-local import of JQuantsMarketData elsewhere in main() once made this name unbound here.
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from stockpilot.__main__ import main as cli

        class Calendar:
            def __init__(self, *args, **kwargs):
                pass

            def calendar(self, start, end):
                return {date(2026, 12, 17): True, date(2026, 12, 18): True}

        seen = {}

        def preopen(reports, day, now, download, previous, search=None, held=None):
            seen.update(day=day, previous=previous, held=held)
            return ["ok"]

        folder = Path(tempfile.mkdtemp())
        args = ["stockpilot", "holdings", "preopen", "--file", str(folder / "h.json"), "--reports", str(folder),
                "--date", "2026-12-18", "--broker", str(folder)]
        with patch("sys.argv", args), patch.dict("os.environ", {"JQUANTS_API_KEY": "k"}), \
                patch("stockpilot.__main__.JQuantsMarketData", Calendar), patch.object(book, "preopen", preopen), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(cli(), 0)
        self.assertEqual(seen, dict(day=date(2026, 12, 18), previous=date(2026, 12, 17), held=[]))

    def test_the_morning_tells_what_to_do_with_the_stocks_held_and_names_no_purchase(self):
        import json
        from stockpilot import held_today

        today, sessions = date(2026, 12, 21), [date(2026, 12, d) for d in (18, 21, 22)]
        folder = Path(tempfile.mkdtemp())
        position = dict(code="80200", name="兼松", shares=100, bought_on="2026-12-18", price="2548",
                        plan=dict(target_pct=0.5, stop_pct=-5.0, max_sessions=3, target_limit=True, stop_order=True, exit_close=True))
        old = dict(code="90000", name="古い候補", status="buy", reasons=["自分で"], breaks=[], cancel=[], disclosures=[])
        (folder / "2026-12-18.json").write_text(json.dumps(dict(
            positions=[dict(position, alerts=["plan_time_tomorrow"], return_pct=-1.0)], watchlist=dict(entries=[old]))))
        cards = held_today.cards([book.Position.from_json(position)], today, sessions, [], None)

        def failed(url):
            raise OSError("down")

        lines = "\n".join(book.preopen(folder, today, datetime(2026, 12, 21, 7, 0, tzinfo=JAPAN.timezone), failed,
                                       date(2026, 12, 18), held=cards))
        view = json.loads((folder / "2026-12-21-preopen.json").read_text())
        for text in (lines, view["summary"]):
            self.assertNotIn("古い候補", text)
            self.assertIn("兼松（8020）", text)
            self.assertIn("12/22（火）", text)
        self.assertIn("12/21（月）は2営業日目", lines)

    def test_fill_and_sell_pick_one_purchase_by_date(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from stockpilot.__main__ import main as cli
        def main(args):
            with patch("sys.argv", ["stockpilot", *args]):
                return cli()
        path = str(Path(tempfile.mkdtemp()) / "h.json")
        plan = ["--target-pct", "10", "--stop-pct", "-8", "--max-sessions", "20"]
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            for day, shares in (("2026-12-09", "10"), ("2026-12-10", "20")):
                self.assertEqual(main(["holdings", "add", "--file", path, "--code", "8154", "--shares", shares,
                                       "--date", day, *plan]), 0)
            # Two open purchases of one code: the command must say which one.
            with self.assertRaises(SystemExit):
                main(["holdings", "fill", "--file", path, "--code", "8154", "--price", "5300"])
            self.assertEqual(main(["holdings", "fill", "--file", path, "--code", "8154", "--price", "5300",
                                   "--bought-on", "2026-12-10"]), 0)
            self.assertEqual(main(["holdings", "sell", "--file", path, "--code", "8154", "--price", "5500",
                                   "--date", "2026-12-20", "--bought-on", "2026-12-09"]), 0)
            # With one purchase left open, no date is needed.
            self.assertEqual(main(["holdings", "sell", "--file", path, "--code", "8154", "--price", "5600",
                                   "--date", "2026-12-21"]), 0)
            with self.assertRaises(SystemExit):
                main(["holdings", "fill", "--file", path, "--code", "8154", "--price", "1", "--bought-on", "2026-12-11"])
        self.assertIn("--bought-on", err.getvalue())
        _, positions = book.load(path)
        self.assertEqual([(p.shares, p.price, p.sold_on, p.sold_price) for p in positions],
                         [(10, None, date(2026, 12, 20), D("5500")), (20, D("5300"), date(2026, 12, 21), D("5600"))])

    def test_plan_is_required_when_buying_and_set_once(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from stockpilot.__main__ import main as cli
        def main(args):
            with patch("sys.argv", ["stockpilot", *args]):
                return cli()
        path = str(Path(tempfile.mkdtemp()) / "h.json")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main(["holdings", "add", "--file", path, "--code", "1961", "--shares", "20", "--date", "2026-12-09"])
            # A position bought before plans existed gets one later, once.
            book.save(path, dict(book.DEFAULT_RULES), [book.Position("19610", 20, date(2026, 12, 9))])
            plan = ["--target-pct", "10", "--stop-pct", "-6", "--max-sessions", "20"]
            self.assertEqual(main(["holdings", "plan", "--file", path, "--code", "1961", "--date", "2026-12-10", *plan]), 0)
            with self.assertRaises(SystemExit):
                main(["holdings", "plan", "--file", path, "--code", "1961", "--target-pct", "20", "--stop-pct", "-6",
                      "--max-sessions", "20"])
            no_target = ["holdings", "add", "--file", path, "--code", "1306", "--shares", "100", "--date", "2026-12-15",
                         "--stop-pct", "-3", "--max-sessions", "20"]
            with self.assertRaises(SystemExit):  # leaving out the take-profit must be said
                main(no_target)
            self.assertEqual(main([*no_target, "--no-target"]), 0)
            with self.assertRaises(SystemExit):  # a limit needs the target it is placed at
                main([*no_target, "--no-target", "--target-limit"])
            limit = ["holdings", "add", "--file", path, "--code", "8020", "--shares", "100", "--date", "2026-12-17",
                     "--price", "2500", "--target-pct", "5", "--target-limit", "--stop-pct", "-5", "--max-sessions", "20"]
            self.assertEqual(main(limit), 0)
        _, positions = book.load(path)
        self.assertEqual(positions[2].plan, dict(target_pct=5.0, stop_pct=-5.0, max_sessions=20, target_limit=True,
                                                 set_on="2026-12-17"))
        self.assertEqual(positions[0].plan, dict(target_pct=10.0, stop_pct=-6.0, max_sessions=20, set_on="2026-12-10"))
        self.assertEqual(positions[1].plan, dict(stop_pct=-3.0, max_sessions=20, set_on="2026-12-15"))
