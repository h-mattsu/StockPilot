import json
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from stockpilot import market_view as mv
from stockpilot import market_web
from stockpilot.market import JAPAN, MarketDataError

DAY = date(2026, 12, 10)  # Thursday
NOW = datetime.combine(DAY, time(18), JAPAN.timezone)


class Source:
    def __init__(self, closes=None, fail=False):
        self.closes, self.fail = closes or [], fail

    def calendar(self, start, end):
        return {start + timedelta(days=k): (start + timedelta(days=k)).weekday() < 5
                for k in range((end - start).days + 1)}

    def records(self, path, params):
        if self.fail:
            raise MarketDataError("403")
        assert path == "/indices/bars/daily/topix"
        start = DAY - timedelta(days=len(self.closes) - 1)
        return [dict(Date=str(start + timedelta(days=k)), C=c) for k, c in enumerate(self.closes)]


def events_file(rows):
    path = Path(tempfile.mkdtemp()) / "events.json"
    path.write_text(json.dumps(dict(checked_at="2026-12-02", coverage={"fomc": "2027-11"}, events=rows)))
    return path


def fred(series_values, cboe=None):
    """Fake fetch for overseas.read_series: {series: [(date, value), ...]}; Cboe files from ``cboe`` ({name: text})
    or unreadable."""
    def fetch(url):
        if "cboe.com" in url:
            name = url.rsplit("/", 1)[1].split("_")[0]
            if not cboe or name not in cboe:
                raise OSError("403")
            return cboe[name].encode()
        series = url.split("id=")[1].split("&")[0]
        rows = "".join(f"{d},{v}\n" for d, v in series_values.get(series, []))
        return f"observation_date,{series}\n{rows}".encode()
    return fetch


class MarketViewTest(TestCase):
    def test_events_are_counted_in_sessions_and_new_york_events_react_the_next_day(self):
        path = events_file([
            dict(id="fomc", name="FOMC", kind="fomc", date="2026-12-10", timezone="America/New_York",
                 source="https://x"),
            dict(id="boj", name="日銀", kind="boj", date="2026-12-18", timezone="Asia/Tokyo", source="https://x"),
            dict(id="far", name="遠い予定", kind="boj", date="2027-01-20", timezone="Asia/Tokyo", source="https://x")])
        rows, _ = mv.events_ahead(Source(), DAY, path)
        got = {r["name"]: (r["first_session"], r["sessions_until"]) for r in rows}
        self.assertEqual(got["FOMC"], ("2026-12-11", 1))   # after the Tokyo close of 12/10
        self.assertEqual(got["メジャーSQ"], ("2026-12-11", 1))   # second Friday, derived from the calendar
        self.assertNotIn("日銀", got)   # 12/18 is 6 sessions ahead
        self.assertNotIn("遠い予定", got)
        self.assertTrue(all(r["sessions_until"] <= mv.EVENT_SESSIONS for r in rows))

    def test_topix_against_its_averages(self):
        closes = [100.0] * 199 + [90.0]
        t = mv.topix_trend(Source(closes), DAY)
        self.assertEqual(t["close"], 90.0)
        self.assertEqual(t["change_1d_pct"], -10.0)
        self.assertLess(t["gap_sma25_pct"], 0)
        self.assertAlmostEqual(t["sma200"], 99.95)
        self.assertNotIn("sma200", mv.topix_trend(Source(closes[-30:]), DAY))

    def test_us_values_are_those_known_at_the_check(self):
        days = [DAY - timedelta(days=k) for k in range(10, -1, -1)]
        values = {s: [(d, 100 + i) for i, d in enumerate(days)] for s in ("SP500", "NASDAQCOM", "VIXCLS", "DEXJPUS")}
        rows, missing = mv.us_markets(fred(values), DAY, NOW)
        # Cboe cannot be read here: it is named, and FRED fills in.
        self.assertEqual(missing, ["Cboe SPX: 403", "Cboe DJX: 403", "Cboe VIX: 403"])
        self.assertEqual(rows["SP500"]["source"], "FRED")
        # 18:00 Tokyo on 12/10 is before the New York close of 12/10, so 12/9 is the latest known close
        self.assertEqual(rows["SP500"]["date"], str(DAY - timedelta(days=1)))
        self.assertEqual(rows["SP500"]["value"], 109.0)

    def test_cboe_gives_the_closes_of_the_same_evening_and_fred_fills_the_rest(self):
        days = [DAY - timedelta(days=k) for k in range(10, -1, -1)]
        values = {s: [(d, 100 + i) for i, d in enumerate(days)] for s in ("SP500", "NASDAQCOM", "VIXCLS", "DEXJPUS")}
        values["SP500"] = values["SP500"][:-3]   # FRED is late
        cboe = dict(SPX="DATE,SPX\n12/08/2026,7257.08\n12/09/2026,7258.07\n12/10/2026,7046.57\n",
                    DJX="DATE,DJX\n12/09/2026,507.35\n12/10/2026,491.49\n",
                    VIX="DATE,OPEN,HIGH,LOW,CLOSE\n12/09/2026,1,1,1,20.73\n12/10/2026,1,1,1,26.23\n")
        morning = datetime.combine(DAY + timedelta(days=1), time(8), JAPAN.timezone)
        rows, missing = mv.us_markets(fred(values, cboe), DAY + timedelta(days=1), morning)
        self.assertEqual(list(rows), ["SP500", "NASDAQCOM", "DOW", "VIXCLS", "DEXJPUS"])
        self.assertEqual((rows["SP500"]["date"], rows["SP500"]["value"], rows["SP500"]["source"]),
                         ("2026-12-10", 7046.57, "Cboe"))
        self.assertEqual(rows["SP500"]["change_1_obs_pct"], -2.91)
        self.assertEqual((rows["DOW"]["value"], rows["VIXCLS"]["value"]), (49149.0, 26.23))
        self.assertEqual(rows["NASDAQCOM"]["source"], "FRED")
        self.assertEqual(missing, [])
        # A newer FRED close wins over an old Cboe file; the Dow has no FRED series.
        old = dict(cboe, SPX="DATE,SPX\n12/07/2026,1\n12/08/2026,2\n")
        values["SP500"] = [(d, 100 + i) for i, d in enumerate(days)]
        rows, _ = mv.us_markets(fred(values, old), DAY + timedelta(days=1), morning)
        self.assertEqual((rows["SP500"]["date"], rows["SP500"]["source"]), ("2026-12-10", "FRED"))
        rows, missing = mv.us_markets(fred(values), DAY + timedelta(days=1), morning)
        self.assertNotIn("DOW", rows)
        self.assertIn("Cboe DJX: 403", missing)
        # Before the New York close of 12/10 the 12/10 row is not known yet.
        rows, _ = mv.us_markets(fred(values, cboe), DAY, NOW)
        self.assertEqual(rows["SP500"]["date"], "2026-12-09")

    def test_preopen_names_what_has_not_arrived(self):
        days = [DAY - timedelta(days=k) for k in range(10, -1, -1)]
        values = {s: [(d, 100 + i) for i, d in enumerate(days)] for s in ("SP500", "NASDAQCOM", "VIXCLS", "DEXJPUS")}
        values["NASDAQCOM"] = values["NASDAQCOM"][:-1]
        friday = DAY + timedelta(days=1)
        monday = friday + timedelta(days=3)
        view = mv.preopen(fred(values), friday, datetime.combine(friday, time(8), JAPAN.timezone))
        self.assertEqual(view["expected_us_session"], "2026-12-10")
        self.assertEqual(view["stale"], ["NASDAQ総合"])
        self.assertEqual(view["unavailable"], ["NYダウ"])
        summary = mv.preopen_summary(view, None)
        self.assertIn("S&P 500 +", summary)
        self.assertIn("（12/10）", summary)
        self.assertRegex(summary, r"NASDAQ総合 [+-][0-9.]+%（12/9）")
        self.assertIn("NASDAQ総合・NYダウ は 12-10 の値がまだない", summary)
        self.assertIn("前営業日の確認がなく、寄付きの注文は判定できない", summary)
        self.assertEqual(mv.last_us_session(monday), friday)
        view["previous_session"] = "2026-12-10"
        undecided = "\n".join(mv.preopen_lines(view, None))
        self.assertIn("前営業日（2026-12-10）の確認がないため、寄付きの注文を判定できない", undecided)
        text = "\n".join(mv.preopen_lines(view, ["監視のETF：買う条件を満たした"]))
        self.assertIn("- 米国 12-10 の値がまだない：NASDAQ総合・NYダウ", text)
        self.assertIn("- 監視のETF：買う条件を満たした", text)
        self.assertIn("買う・売るの条件には使っていない", text)

    def test_preopen_uses_web_only_for_missing_or_old_quotes(self):
        friday = DAY + timedelta(days=1)
        morning = datetime.combine(friday, time(7), JAPAN.timezone)
        days = [DAY - timedelta(days=k) for k in range(6, -1, -1)]
        fetch = fred({"SP500": [(day, 100 + i) for i, day in enumerate(days)],
                      "NASDAQCOM": [(day, 100 + i) for i, day in enumerate(days[:-1])]})
        article = dict(key="NASDAQCOM", date=str(DAY), value=103, point_change=-2, observed_at=None,
                       url="https://apnews.com/article/market-close")
        usd = dict(article, key="DEXJPUS", value=161.8, point_change=None, observed_at="2026-12-10T16:40:00-05:00")
        rows = [article, usd, dict(article, key="DOW", date="2026-12-09"),
                dict(article, key="VIXCLS", url="https://apnews.com.example.invalid/article/close")]
        run = mock.Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps({
            "structured_output": {"quotes": rows}})))
        with mock.patch.object(market_web, "claude_binary", return_value="claude"):
            search = mock.Mock(side_effect=lambda day, now, keys: market_web.search(day, now, keys, runner=run))
            view = mv.preopen(fetch, friday, morning, search)
            search.assert_called_once_with(DAY, morning, ["NASDAQCOM", "DOW", "VIXCLS", "DEXJPUS"])
            mv.preopen(fetch, friday, morning.replace(hour=9), search)
            self.assertEqual(search.call_count, 1)
        args = run.call_args.args[0]
        self.assertIn("WebSearch,WebFetch", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertEqual(view["us"]["SP500"]["source"], "FRED")
        self.assertEqual(view["us"]["NASDAQCOM"]["change_1_obs_pct"], -1.90)
        self.assertEqual(view["us"]["DEXJPUS"]["observed_at"], "2026-12-11T06:40:00+09:00")
        self.assertEqual(view["unavailable"], ["NYダウ", "VIX"])
        self.assertEqual(view["stale"], [])
        view["previous_session"] = str(DAY)
        self.assertIn("NASDAQ総合／apnews.com", "\n".join(mv.preopen_lines(view, [])))

    def test_preopen_still_searches_when_csv_fails(self):
        def failed(url):
            raise OSError("offline")

        friday = DAY + timedelta(days=1)
        search = mock.Mock(return_value=({}, ["ウェブ検索: 結果を読み取れなかった"]))
        view = mv.preopen(failed, friday, datetime.combine(friday, time(7), JAPAN.timezone), search)
        self.assertEqual(len(search.call_args.args[2]), 5)
        self.assertEqual(len(view["unavailable"]), 5)
        self.assertIn("ウェブ検索: 結果を読み取れなかった", view["missing"])

    def test_web_search_tries_codex_when_claude_fails(self):
        morning = datetime.combine(DAY + timedelta(days=1), time(7), JAPAN.timezone)
        row = dict(key="DOW", date=str(DAY), value=47916.42, point_change=202.91, observed_at=None,
                   url="https://www.nasdaq.com/articles/market-close")

        def runner(args, **kwargs):
            if args[0] == "claude":
                return SimpleNamespace(returncode=1)
            self.assertEqual(args[0], "codex")
            self.assertIn("--search", args)
            Path(args[args.index("-o") + 1]).write_text(json.dumps({"quotes": [
                row, dict(row, key="DEXJPUS", value=162.12, point_change=None,
                          observed_at="2026-12-10T15:00:00-05:00")]}))
            return SimpleNamespace(returncode=0)

        with mock.patch.object(market_web, "claude_binary", return_value="claude"), \
             mock.patch.object(market_web.shutil, "which", return_value="codex"):
            quotes, gaps = market_web.search(DAY, morning, ["DOW", "DEXJPUS"], runner=runner)
        self.assertEqual(gaps, [])
        self.assertEqual(list(quotes), ["DOW"])
        self.assertEqual(quotes["DOW"]["change_1_obs_pct"], 0.43)

    def test_a_part_that_fails_is_named_and_the_rest_is_kept(self):
        market, missing = mv.view(Source(fail=True), DAY, NOW, fred({}),
                                  events_path=events_file([]))
        self.assertIn("events", market)
        self.assertNotIn("topix", market)
        self.assertTrue(any(m.startswith("TOPIX") for m in missing))
        self.assertTrue(any(m.startswith("米国市場") for m in missing))
        text = "\n".join(mv.lines(market))
        self.assertIn("メジャーSQ（12-11、1営業日後に反映）", text)
        self.assertIn("参考", text)
        self.assertIn("大きな予定はない", "\n".join(mv.lines(dict(note=mv.NOTE, events=[]))))


class HoldingsReportTest(TestCase):
    def test_market_section_is_written_and_does_not_change_alerts(self):
        from tests.test_holdings import HoldingsTest

        case = HoldingsTest("test_returns_rules_and_topix")
        case.setUp()
        plain = case.run_check()
        market = dict(note=mv.NOTE, events=[dict(name="FOMC", kind="fomc", date="2026-12-16",
                                                 first_session="2026-12-17", sessions_until=4)],
                      topix=dict(close=3000.0, change_1d_pct=-1.2, sma25=3050.0, gap_sma25_pct=-1.64))
        case.dir = case.dir / "again"
        with_market = case.run_check(market=lambda: (market, ["米国市場: x"]))
        self.assertEqual([r["alerts"] for r in plain["positions"]], [r["alerts"] for r in with_market["positions"]])
        self.assertIn("米国市場: x", with_market["missing"])
        text = (case.dir / "reports" / "2026-12-11.md").read_text(encoding="utf-8")
        self.assertIn("## 市場の状況（参考）", text)
        self.assertIn("FOMC（12-17、4営業日後に反映）", text)
        self.assertIn("25日平均より下（-1.64%）", text)

    def test_a_failing_market_view_does_not_stop_the_check(self):
        from tests.test_holdings import HoldingsTest

        case = HoldingsTest("test_returns_rules_and_topix")
        case.setUp()

        def boom():
            raise RuntimeError("down")
        report = case.run_check(market=boom)
        self.assertIsNone(report["market"])
        self.assertIn("市場の状況: down", report["missing"])
