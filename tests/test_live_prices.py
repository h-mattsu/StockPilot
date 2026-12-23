"""The tab of the price now against the page's limit: today's quote only, the words of the state, the daily run."""

from datetime import date, datetime, time
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from stockpilot import live_prices as lp
from stockpilot import watch_publish as wp
from stockpilot.market import JAPAN

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import daily_record as dr  # noqa: E402

TODAY = date(2026, 12, 24)


def chart(price, at, low, opens=(100.0,), previous=101.0):
    body = dict(chart=dict(result=[dict(meta=dict(regularMarketPrice=price, regularMarketTime=int(at.timestamp()),
                                                  regularMarketDayLow=low, regularMarketDayHigh=price + 1,
                                                  chartPreviousClose=previous),
                                        indicators=dict(quote=[dict(open=[None, *opens])]))]))
    return json.dumps(body).encode()


def at(h, m=0, day=TODAY):
    return datetime.combine(day, time(h, m), JAPAN.timezone)


class Quote(unittest.TestCase):
    def test_todays_quote(self):
        q = lp.quote(lambda url: chart(99.0, at(10, 5), 98.0), "84100", TODAY)
        self.assertEqual((q["price"], q["low"], q["open"], q["previous"]), (99.0, 98.0, 100.0, 101.0))

    def test_yesterdays_quote_is_not_today(self):
        self.assertIsNone(lp.quote(lambda url: chart(99.0, at(15, 30, date(2026, 12, 23)), 98.0), "84100", TODAY))

    def test_the_four_digit_code_is_asked(self):
        urls = []
        lp.quote(lambda url: urls.append(url) or chart(99.0, at(10), 98.0), "84100", TODAY)
        self.assertIn("/8410.T?", urls[0])


class State(unittest.TestCase):
    def q(self, price, low):
        return dict(price=price, low=low)

    def test_words(self):
        row = dict(limit=100.0, status="buy", wide=False)
        self.assertTrue(lp.state(row, self.q(101, 100)).startswith("**届いた**"))
        self.assertEqual(lp.state(row, self.q(100.8, 100.5)), "あと 0.8%（指値の近く）")
        self.assertEqual(lp.state(row, self.q(103, 102)), "まだ上")
        self.assertTrue(lp.state(dict(row, status="held"), self.q(90, 90)).startswith("保有中"))


ROW = dict(code="84100", name="セブン銀行（8410）", status="buy", group=0, close=100.0, limit=95.0, target=96.0,
           stop=92.0, verdict="終値条件を満たした", candidate=True, cancel=False, waiting=None, wide=False,
           range_pct=1.0, deep=None, deep_stop=None, max_yen=500000, next_earnings=None, earnings_in_plan=False)


class IfBuying(unittest.TestCase):
    def test_the_evening_terms(self):
        self.assertEqual(lp.if_buying(ROW), "95円以下・逆指値 92円・利確 96円・100株 9,500円")

    def test_over_the_cap(self):
        self.assertIn("**上限超え**", lp.if_buying(dict(ROW, limit=6000.0, max_yen=500000)))

    def test_wide_movers_use_the_deep_limit_and_sell_the_same_day(self):
        row = dict(ROW, wide=True, deep=90.0, deep_stop=87.0)
        self.assertTrue(lp.if_buying(row).startswith("深い指値 90円以下・当日の引けで売る・逆指値 87円"))
        self.assertEqual(lp.shown_limit(row), 90.0)

    def test_not_bought(self):
        self.assertEqual(lp.if_buying(dict(ROW, cancel=True, verdict="やめる条件に当たった")), "買わない（やめる条件に当たった）")
        self.assertEqual(lp.if_buying(dict(ROW, candidate=False, verdict="待つ")), "候補外（待つ）")


class Warnings(unittest.TestCase):
    def q(self, price, open_, high=None, previous=100.0):
        return dict(price=price, open=open_, high=high or max(price, open_), low=min(price, open_), previous=previous)

    def test_a_fall_of_the_stock_alone_or_with_the_market(self):
        market = self.q(99.5, 100.0)
        self.assertIn("この銘柄だけの下げ", lp.warnings(ROW, self.q(97.0, 100.0), market, set(), TODAY))
        self.assertIn("相場と一緒の下げ", lp.warnings(ROW, self.q(97.0, 100.0), self.q(97.5, 100.0), set(), TODAY))
        self.assertEqual(lp.warnings(ROW, self.q(99.0, 100.0), market, set(), TODAY), "—")

    def test_high_open_disclosure_and_earnings(self):
        text = lp.warnings(dict(ROW, next_earnings="2026-12-28"), self.q(104.0, 104.0), None, {"8410"}, TODAY,
                           {"84100": date(2026, 12, 15)})
        for words in ("今日の開示あり", "寄り +4.0%：追わない", "12/15 に決算などを開示", "決算 12/28"):
            self.assertIn(words, text)


class Make(unittest.TestCase):
    def test_uses_the_newest_page_before_today_and_tells_unread_stocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for day, limit in (("2026-12-22", 1.0), ("2026-12-23", 95.0), ("2026-12-24", 2.0)):
                Path(tmp, f"{day}-limits.json").write_text(json.dumps(dict(day=day, rows=[
                    dict(ROW, limit=limit), dict(ROW, code="27300", name="エディオン（2730）", limit=limit)])))
            Path(tmp, f"{TODAY}-disclosures.json").write_text(json.dumps(dict(rows={"84100": [
                dict(title="x", published_at="2026-12-24T10:00:00+09:00", hold=True)]})))

            def fetch(url):
                if "2730" in url:
                    raise OSError("down")
                if "1306" in url:
                    return chart(100.0, at(10, 5), 99.0, opens=(100.0,), previous=100.0)
                return chart(99.0, at(10, 5), 98.0)

            path, read = lp.make(TODAY, at(10, 30), tmp, fetch, reports_dir=tmp, supply_root=tmp)
            text = path.read_text(encoding="utf-8")
        self.assertEqual((path.name, read), ("2026-12-24-live.md", 1))
        self.assertIn("12/23 の夜のページ", text)
        self.assertIn("相場（TOPIX連動ETF 1306）：前日比 +0.0%、寄りから +0.0%", text)
        self.assertIn("| セブン銀行（8410） | 99<br>-2.0% | -1.0%<br>-1.0% | 95<br>まだ上 | 95円以下", text)
        self.assertIn("**今日の開示あり：先に読む**", text)
        self.assertIn("読めなかった銘柄：エディオン（2730）", text)

    def test_nothing_without_a_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lp.make(TODAY, at(10), tmp, None), (None, 0))


class Publish(unittest.TestCase):
    def test_copied_into_its_own_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "data" / "watch"
            folder.mkdir(parents=True)
            (folder / "doc.json").write_text(json.dumps(dict(doc_id="d", node="main", live_node="tab3")))
            (folder / f"{TODAY}-live.md").write_text("| a | b |\n| --- | --- |\n| 1 | 2 |\n")
            runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="PUBLISHED rev=3", stderr=""))
            with mock.patch.object(wp, "claude_binary", return_value="claude"):
                self.assertTrue(wp.publish_live(tmp, TODAY, lambda m: None, runner))
            self.assertIn('"id": "tab3"', runner.call_args[0][0][2])
            self.assertTrue((folder / f"{TODAY}-live-body.html").exists())


class DailyRun(unittest.TestCase):
    def test_runs_in_the_session_when_the_doc_has_the_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "doc.json"
            with mock.patch.object(dr, "WATCH", Path(tmp)), mock.patch.object(dr, "cli") as cli:
                config.write_text("{}")
                dr.live_prices_tab(at(10))
                config.write_text('{"live_node": "x"}')
                dr.live_prices_tab(at(8, 50))
                dr.live_prices_tab(datetime.combine(date(2026, 12, 26), time(10), JAPAN.timezone))  # Saturday
                cli.assert_not_called()
                dr.live_prices_tab(at(10))
                cli.assert_called_once_with("live-prices", "--date", "2026-12-24", "--publish")


if __name__ == "__main__":
    unittest.main()
