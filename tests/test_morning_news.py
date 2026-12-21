import json
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from stockpilot import holdings, morning_news as mn

JST = timezone(timedelta(hours=9))
TODAY = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 8, 40, tzinfo=JST)


def feed(rows, missing_days=()):
    """TDnet pages from ``(day, time, code, title, history)``."""
    def fetch(url):
        day = url[-13:-5]
        if day in missing_days:
            raise HTTPError(url, 404, "Not Found", None, None)
        mine = [(i, r) for i, r in enumerate(rows) if r[0] == day]
        cells = "".join(f'<tr><td class="kjTime">{t}</td><td class="kjCode">{c}</td><td class="kjTitle"><a href="{i}1.pdf">'
                        f'{title}</a></td><td class="kjHistroy">{h}</td></tr>' for i, (_, t, c, title, h) in mine)
        text = "" if mine else "に開示された情報はありません"
        return f"<html><body><div>{day[:4]}年{day[4:6]}月{day[6:]}日{text}</div><table>{cells}</table></body></html>".encode()
    return fetch


class MorningNewsTest(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.list = self.dir / "watchlist.json"
        self.write(["10000", "20000", "30000"])
        (self.dir / "2026-12-18.json").write_text(json.dumps(dict(positions=[dict(code="80200", name="兼松")])))
        clock = patch("stockpilot.company_news.datetime", wraps=datetime)
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)

    def write(self, codes):
        entries = [dict(code=c, name=f"N{c}", added_on="2026-12-01", buy=dict(below_sma=20), cancel=dict(until="2027-01-29"),
                        plan=dict(stop_pct=-3.0, max_sessions=1)) for c in codes]
        self.list.write_text(json.dumps(dict(rules={}, entries=entries)))

    def check(self, rows, missing=(), now=NOW):
        self.waits = []
        return mn.check(self.dir, self.list, now, feed(rows, missing), pause=self.waits.append)

    def test_disclosures_since_the_last_close(self):
        got = self.check([
            ("20261218", "15:00", "10000", "業績予想の修正に関するお知らせ", ""),  # before the close: read in the evening
            ("20261218", "16:00", "20000", "通期業績予想の修正に関するお知らせ", ""),
            ("20261221", "08:30", "30000", "新製品に関するお知らせ", ""),
            ("20261221", "08:00", "80200", "特別損失の計上", ""),
            ("20261221", "08:50", "10000", "業績予想の修正", ""),  # after the check
            ("20261221", "08:00", "99990", "業績予想の修正", "")])
        self.assertEqual((got["status"], sorted(got["rows"])), ("ok", ["2000", "3000", "8020"]))
        self.assertEqual([mn.reason_to_wait(got, c) for c in ("10000", "20000", "30000", "80200")],
                         [None, "開示あり", None, "開示あり"])
        self.assertIn(f"08:40時点で4銘柄を確認。**保有中で開示あり** 兼松（8020）（{mn.HELD_ACTION}）。**見送り** N20000（2000）", mn.summary(got))
        text = "\n".join(mn.lines(got))
        self.assertIn("| N20000（2000） | 見送り（読むまで注文しない） | 12/18 16:00 [通期", text)
        self.assertIn(f"| 兼松（8020） | 保有中：{mn.HELD_ACTION} |", text)
        self.assertIn("| N30000（3000） | 参考 |", text)
        self.assertEqual(mn.for_session(self.dir, "2026-12-18"), got)
        self.assertIsNone(mn.for_session(self.dir, "2026-12-17"))

    def test_results_are_not_ordered_that_day_even_when_read(self):
        got = self.check([("20261218", "15:30", "10000", "2027年3月期 第3四半期決算短信〔日本基準〕（連結）", ""),
                          ("20261218", "16:00", "20000", "（訂正）決算短信の一部訂正について", "")])
        self.assertEqual([mn.reason_to_wait(got, c) for c in ("10000", "20000")], ["決算の直後", "開示あり"])
        self.assertIn("| N10000（1000） | 見送り（決算の直後。今日は注文しない） |", "\n".join(mn.lines(got)))

    def test_an_edited_row_holds_the_stock_back(self):
        got = self.check([("20261221", "08:00", "10000", "お知らせ", "更新"), ("20261218", "14:00", "20000", "お知らせ", "更新")])
        self.assertEqual((got["unread"], got["status"]), (["1000"], "ok"))
        self.assertEqual(mn.reason_to_wait(got, "10000"), "開示を確認できず")
        self.assertIn("見送り", mn.summary(got))

    def test_a_list_that_cannot_be_read_is_never_no_news(self):
        got = self.check([], missing=("20261221",))
        self.assertEqual((got["status"], len(self.waits)), ("partial", 2))
        self.assertIn("今朝の開示一覧はまだ読めていない", mn.summary(got))
        mn.path(self.dir, TODAY).unlink()
        got = self.check([], missing=("20261218",))
        self.assertEqual(got["status"], "failed")
        self.assertIn("自分で確かめるまで注文しない", mn.summary(got))
        self.assertNotIn("開示はありません", "\n".join(mn.lines(got)))

    def test_failed_dates_retain_warnings_without_hiding_new_ones(self):
        old = ("20261218", "16:00", "20000", "配当予想の修正", "")
        new = ("20261221", "08:30", "10000", "業績予想の修正", "")
        good = self.check([old], now=NOW.replace(hour=7, minute=0))
        mixed = self.check([new], missing=("20261218",))
        self.assertEqual(mixed["status"], "failed")
        self.assertEqual(mixed["successful"]["2026-12-18"], good["checked_at"])
        self.assertEqual(mn.reason_to_wait(mixed, "10000"), "開示あり")
        text = "\n".join(mn.lines(mixed))
        for word in ("未確認", "配当予想の修正", "業績予想の修正", "07:00"):
            self.assertIn(word, text)
        self.assertIn("N10000", mn.summary(mixed))
        mn.mark_failed(self.dir, TODAY, NOW, "x")
        self.assertEqual(mn.saved_check(self.dir, TODAY)["rows"], mixed["rows"])
        self.assertEqual(self.check([new])["status"], "ok")
        self.assertFalse(mn.outdated(self.dir, self.list, TODAY))
        self.write(["10000", "40000"])
        self.assertTrue(mn.outdated(self.dir, self.list, TODAY))
        self.assertEqual(mn.reason_to_wait(good, "40000"), "開示を確認できず")
        self.assertEqual(self.check([], missing=("20261221",))["status"], "partial")

    def test_new_holdings_and_broker_only_purchases_are_checked_after_the_evening_report(self):
        self.check([])
        positions = [dict(code="46810", name="リゾート", bought_on="2026-12-18", shares=200)]
        (self.dir / "holdings.json").write_text(json.dumps(dict(positions=positions)))
        self.assertTrue(mn.outdated(self.dir, self.list, TODAY))
        with patch("stockpilot.trade_log.load", return_value=([], [])), \
                patch("stockpilot.trade_log.match", return_value=([], [dict(code="4567", name="CSV")])):
            got = mn.check(self.dir, self.list, NOW, feed([
                ("20261221", "08:30", "46810", "業績予想の修正", ""),
                ("20261221", "08:30", "45670", "決算短信", "")]), broker_dir=self.dir)
            self.assertFalse(mn.outdated(self.dir, self.list, TODAY, broker_dir=self.dir))
        self.assertEqual(got["held"], ["4567", "4681"])
        self.assertEqual(sorted(got["rows"]), got["held"])
        self.assertNotIn("8020", got["codes"])

    def test_the_notification_is_told_again_only_when_it_changed(self):
        told = lambda: [a for a in holdings.pending_alerts(self.dir) if a.startswith("朝の開示確認")]
        with patch.object(holdings, "action_lines", lambda report: []):
            self.check([], now=NOW.replace(hour=7, minute=0))
            self.assertEqual(told(), ["朝の開示確認：07:00時点で4銘柄を確認。見送りなし"])
            self.check([])
            self.assertEqual(told(), [])
            self.check([("20261221", "08:30", "10000", "業績予想の修正", "")])
            self.assertIn("見送り N10000（1000）", told()[0])

    def test_a_crash_is_written_down(self):
        mn.mark_failed(self.dir, TODAY, NOW, "止まった")
        saved = mn.for_session(self.dir, "2026-12-18")
        self.assertIn("未確認", mn.summary(saved))
        self.assertIsNone(mn.reason_to_wait(saved, "10000"))

    def test_during_the_session_only_new_disclosures_to_read_are_told(self):
        told = lambda: holdings.pending_alerts(self.dir)
        at = lambda hour, minute: NOW.replace(hour=hour, minute=minute)
        old = ("20261221", "08:30", "20000", "配当予想の修正", "")
        step = lambda now, rows, missing=(): mn.intraday(self.dir, TODAY, lambda: self.check(rows, missing, now))
        with patch.object(holdings, "action_lines", lambda report: []):
            self.check([old])
            self.assertEqual(len(told()), 1)
            self.assertTrue(step(at(9, 15), [old, ("20261221", "09:10", "30000", "新製品のお知らせ", "")]))
            self.assertEqual((told(), mn.page_due(self.dir, TODAY)), ([], False))  # nothing that must be read
            rows = [old, ("20261221", "13:00", "80200", "業績予想の修正", ""), ("20261221", "13:05", "10000", "決算短信", "")]
            self.assertTrue(step(at(13, 15), rows))
            self.assertEqual(told(), [f"新しい開示 N10000（1000）：13:05 決算短信（{mn.WATCHED_ACTION}）",
                                      f"新しい開示 兼松（8020）：13:00 業績予想の修正（保有中。{mn.HELD_ACTION}）"])
            self.assertTrue(mn.page_due(self.dir, TODAY))
            self.assertTrue(step(at(13, 30), rows))
            self.assertEqual((told(), mn.page_due(self.dir, TODAY)), ([], True))  # the page was not made: still due
            mn.page_done(self.dir, TODAY, mn.important(mn.saved_check(self.dir, TODAY)))
            self.assertFalse(mn.page_due(self.dir, TODAY))

    def test_alert_changes_when_a_watched_stock_is_bought(self):
        rows = [("20261221", "08:30", "10000", "業績予想の修正", "")]
        with patch.object(holdings, "action_lines", lambda report: []):
            self.check(rows)
            holdings.pending_alerts(self.dir)
            pos = dict(code="10000", name="N1", bought_on="2026-12-21", shares=100)
            (self.dir / "holdings.json").write_text(json.dumps(dict(positions=[pos])))
            self.check(rows, now=NOW.replace(hour=10))
            self.assertIn("保有中。", holdings.pending_alerts(self.dir)[0])
            self.assertEqual(holdings.pending_alerts(self.dir), [])

    def test_reads_failing_in_a_row_are_told_once(self):
        told = lambda: holdings.pending_alerts(self.dir)
        step = lambda minute, missing=("20261221",): mn.intraday(
            self.dir, TODAY, lambda: self.check([], missing, NOW.replace(hour=10, minute=minute)))
        with patch.object(holdings, "action_lines", lambda report: []):
            self.check([])
            told()
            self.assertEqual([(step(m), len(told())) for m in (0, 15, 30)], [(False, 0), (False, 1), (False, 0)])
            self.assertEqual((step(45, ()), told()), (True, []))
            self.assertEqual([(step(m), len(told())) for m in (50, 55)], [(False, 0), (False, 1)])

    def test_the_warning_names_what_to_read_and_the_checks_to_come(self):
        report = dict(date="2026-12-18", checked_at="2026-12-18T17:30:00+09:00", positions=[dict(code="80200", name="兼松")])
        sessions = [date(2026, 12, 21), date(2026, 12, 22)]
        calm = "\n".join(mn.banner(self.check([]), report, sessions))
        self.assertIn("| なし | 重要な開示はありません |\n| 最後の確認 | 2026-12-21 08:40 |\n"
                      "| この後の確認 | 2026-12-21 12:00・2026-12-21 14:30・2026-12-22 07:00", calm)
        found = mn.banner(self.check([("20261221", "08:00", "80200", "特別損失の計上", ""),
                                      ("20261221", "08:10", "10000", "決算短信", "")]), report, sessions)
        self.assertEqual([x.split(" ")[1] for x in found if x.startswith("| ")][2:],
                         ["保有中", "監視中", "最後の確認", "この後の確認"])
        self.assertNotIn("重要な開示はありません", "\n".join(found))
        mn.path(self.dir, "2026-12-21").unlink()  # a complete check would stand
        failed = "\n".join(mn.banner(self.check([], missing=["20261221"]), report, sessions))
        self.assertIn("| 未確認 |", failed)
        self.assertNotIn("重要な開示はありません", failed)

    def test_the_warning_of_the_evening_check(self):
        def news(clock, title):
            return dict(title=title, published_at=f"2026-12-18T{clock}:00+09:00", original_url="https://example.com/a.pdf")
        report = dict(date="2026-12-18", checked_at="2026-12-18T17:30:00+09:00", disclosures_read=dict(until="2026-12-18T17:30:00+09:00"),
                      positions=[dict(code="80200", name="兼松", disclosures=[news("13:00", "業績予想の修正")])],
                      watchlist=dict(entries=[dict(code="10000", name="N1", disclosures=[news("13:00", "決算短信")]),
                                              dict(code="20000", name="N2", disclosures=[news("16:00", "配当の修正")])]))
        text = "\n".join(mn.banner(None, report, [date(2026, 12, 21)]))
        self.assertIn("| 保有中 | **兼松（8020）** 12/18 13:00 [業績予想の修正](<https://example.com/a.pdf>)", text)
        self.assertIn("| 監視中 | **N2（2000）**", text)
        calm = "\n".join(mn.banner(None, dict(report, positions=[], watchlist=dict(entries=[])), None, ["30000"]))
        self.assertIn("重要な開示はありません（後から追加した監視・保有1銘柄は未確認。次の確認で読む）", calm)
        self.assertNotIn("N1", text)  # before the close: the next morning does not hold it back either
        self.assertEqual([mn.reason(None, report, c) for c in ("80200", "10000", "20000")], ["開示あり", None, "開示あり"])
        self.assertIn("| 未確認 |", "\n".join(mn.banner(None, dict(report, missing=["TDnet 2026-12-18: 404"]), None)))

    def test_the_warning_is_drawn_by_its_widget(self):
        from stockpilot import watch_publish as wp

        report = dict(date="2026-12-18", checked_at="2026-12-18T17:30:00+09:00", positions=[])
        saved = self.check([("20261221", "08:00", "80200", "'特別'損失の計上", "")])
        page = "\n".join(mn.banner(saved, report, [date(2026, 12, 21)]) + ["## 次", "", "本文"])
        html, widget, rest = wp.page_parts(page, "2026-12-18", {mn.ALERT: "w-1"})
        self.assertEqual((html[0], widget[:2], rest[0]), ("html", ("widget", "w-1"), "html"))
        self.assertIn("{k:'held', t:'**兼松（8020）** 12/21 08:00 '", widget[2])
        self.assertIn("n:'\\'特別\\'損失の計上', u:'0'}", widget[2])
        self.assertIn("r.u === '0' ? <a href='https://www.release.tdnet.info/inbs/", widget[2])
        self.assertIn("{k:'due', t:'12/21 12:00', u:'2026-12-21T12:00:00+09:00'}", widget[2])
        self.assertIn("<table>", wp.to_html(page))  # without a widget it stays a table
