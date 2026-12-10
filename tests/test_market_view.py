import json
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest import TestCase

from stockpilot import market_view as mv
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


def fred(series_values):
    """Fake fetch for overseas.read_series: {series: [(date, value), ...]}."""
    def fetch(url):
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
        self.assertEqual(missing, [])
        # 18:00 Tokyo on 12/10 is before the New York close of 12/10, so 12/9 is the latest known close
        self.assertEqual(rows["SP500"]["date"], str(DAY - timedelta(days=1)))
        self.assertEqual(rows["SP500"]["value"], 109.0)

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
