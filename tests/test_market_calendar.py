from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from stockpilot import forward, market_calendar
from stockpilot.market import JAPAN


def weekdays(start, end, closed=()):
    days, d = [], start
    while d <= end:
        if d.weekday() < 5 and d not in closed:
            days.append(d)
        d += timedelta(days=1)
    return days


DATA = {"checked_at": "2026-12-02", "coverage": {"boj": "2027-12", "jp_cpi": "2026-11"}, "events": [
    {"id": "fomc-2026-12-09", "name": "FOMC", "kind": "fomc", "date": "2026-12-09",
     "timezone": "America/New_York", "source": "https://example.org/fomc"},
    {"id": "boj-2026-12-18", "name": "日銀", "kind": "boj", "date": "2026-12-18",
     "timezone": "Asia/Tokyo", "source": "https://example.org/boj"},
    {"id": "us-jobs-2026-12-04", "name": "雇用統計", "kind": "us_jobs", "date": "2026-12-04",
     "timezone": "America/New_York", "source": "https://example.org/jobs"},
]}


class CalendarTest(unittest.TestCase):
    def test_sq_moves_to_previous_session_on_a_holiday(self):
        sessions = weekdays(date(2027, 1, 1), date(2027, 1, 31), closed={date(2027, 1, 8)})
        rows = {r["date"]: r for r in market_calendar.sq_days(sessions)}
        self.assertIn("2027-01-07", rows)  # the second Friday (8th) is closed
        march = market_calendar.sq_days(weekdays(date(2027, 3, 1), date(2027, 3, 31)))
        self.assertEqual((march[0]["date"], march[0]["kind"]), ("2027-03-12", "major_sq"))

    def test_new_york_events_react_in_the_next_tokyo_session(self):
        sessions = weekdays(date(2026, 12, 1), date(2026, 12, 31))
        report = market_calendar.upcoming(date(2026, 12, 2), sessions, DATA)
        found = {e["id"]: e for e in report["events"]}
        self.assertEqual(found["us-jobs-2026-12-04"]["first_session"], "2026-12-07")  # Friday NY -> Monday
        self.assertEqual(found["us-jobs-2026-12-04"]["sessions_until"], 3)
        self.assertEqual(found["fomc-2026-12-09"]["first_session"], "2026-12-10")
        self.assertEqual(found["boj-2026-12-18"]["first_session"], "2026-12-18")
        self.assertEqual(found["sq-2026-12-11"]["kind"], "major_sq")
        self.assertTrue(any("jp_cpi" in note for note in report["unchecked"]))

    def test_events_already_reacted_or_beyond_horizon_are_left_out(self):
        sessions = weekdays(date(2026, 12, 1), date(2026, 12, 31))
        report = market_calendar.upcoming(date(2026, 12, 7), sessions, DATA, horizon=3)
        ids = [e["id"] for e in report["events"]]
        self.assertNotIn("us-jobs-2026-12-04", ids)
        self.assertNotIn("boj-2026-12-18", ids)
        with self.assertRaises(ValueError):
            market_calendar.upcoming(date(2026, 12, 5), sessions, DATA)  # Saturday

    def test_repository_events_file_loads(self):
        data = market_calendar.load()
        self.assertTrue(all(e["source"].startswith("https://") for e in data["events"]))

    def test_estimated_results_date_in_sessions(self):
        prepared = {"as_of": "2026-12-01T17:00:00+09:00", "symbols": {
            "1": {"fundamentals": {"earnings": {"estimated_date": "2026-12-04", "basis": "x"}}},
            "2": {"fundamentals": {"earnings": {"estimated_date": None, "missing": ["なし"]}}},
            "3": {"fundamentals": {"earnings": {"estimated_date": "2027-03-01"}}}}}
        out = market_calendar.earnings(prepared, weekdays(date(2026, 12, 1), date(2027, 1, 31)))
        self.assertEqual(out["1"]["sessions_until"], 3)
        self.assertIsNone(out["2"]["estimated_date"])
        self.assertFalse(out["3"]["within_horizon"])

    def test_announced_results_date_replaces_the_estimate(self):
        prepared = {"as_of": "2026-12-01T17:00:00+09:00", "symbols": {
            "1": {"fundamentals": {"earnings": {"estimated_date": "2027-02-10", "basis": "x"}}},
            "2": {"fundamentals": {"earnings": {"estimated_date": None, "missing": ["なし"]}}}}}
        rows = [{"Date": "2026-12-08", "Code": "1", "FQ": "第３四半期"},
                {"Date": "2026-11-19", "Code": "2", "FQ": "第２四半期"},  # already out: ignored
                {"Date": None, "Code": "3"}]
        announced = market_calendar.announced_results(rows, date(2026, 12, 1))
        self.assertEqual(set(announced), {"1"})
        out = market_calendar.earnings(prepared, weekdays(date(2026, 12, 1), date(2027, 1, 31)), announced=announced)
        self.assertEqual(out["1"]["announced_date"], "2026-12-08")
        self.assertEqual(out["1"]["estimated_date"], "2027-02-10")
        self.assertEqual(out["1"]["basis"], "announced")
        self.assertEqual(out["1"]["sessions_until"], 5)
        self.assertIsNone(out["2"]["estimated_date"])


class NewsTest(unittest.TestCase):
    prepared = {"date": "2026-12-02", "input_sha256": "x", "input": {"symbols": {
        "65010": {"qualitative": {}, "metrics": {"close_yen": 1}}}}}
    deadline = datetime(2026, 12, 3, 9, 0, tzinfo=JAPAN.timezone)
    now = datetime(2026, 12, 2, 22, 0, tzinfo=JAPAN.timezone)

    def news(self, **change):
        item = dict(id="boj-hint", scope="market", title="t", source="Reuters", url="https://example.org/a",
                    published="2026-12-02T18:00:00+09:00", fetched_at="2026-12-02T21:00:00+09:00",
                    summary="要約", relevance="関連")
        item.update(change)
        return dict(date="2026-12-02", author="Claude", items=[item],
                    searches=[dict(scope="market", query="日銀 利上げ", fetched_at="2026-12-02T20:50:00+09:00",
                                   found=1)])

    def test_valid_news_passes_and_can_be_cited(self):
        news = self.news(scope="code:65010")
        forward.validate_news(news, self.prepared, self.deadline, self.now)
        row = self.prepared["input"]["symbols"]["65010"]
        context = {"calendar": {"events": [{"id": "fomc-2026-12-09"}]}}
        self.assertTrue(forward.evidence_exists(row, "news:boj-hint", context, news))
        self.assertTrue(forward.evidence_exists(row, "event:fomc-2026-12-09", context, news))
        self.assertFalse(forward.evidence_exists(row, "news:other", context, news))

    def test_rejects_late_fetches_future_publication_copies_and_unknown_codes(self):
        cases = [dict(fetched_at="2026-12-03T09:30:00+09:00"),  # after the open
                 dict(fetched_at="2026-12-02T23:00:00+09:00"),  # after the commit time
                 dict(published="2026-12-02T21:30:00+09:00"),  # published after it was fetched
                 dict(fetched_at="2026-12-02T14:00:00+09:00"),  # before the close
                 dict(summary="あ" * 401),
                 dict(scope="code:99990"),
                 dict(url="http://example.org/a")]
        for change in cases:
            with self.assertRaises(ValueError, msg=str(change)):
                forward.validate_news(self.news(**change), self.prepared, self.deadline, self.now)

    def test_searches_are_required_even_when_nothing_was_found(self):
        empty = dict(self.news(), items=[])
        forward.validate_news(empty, self.prepared, self.deadline, self.now)
        with self.assertRaises(ValueError):
            forward.validate_news(dict(empty, searches=[]), self.prepared, self.deadline, self.now)


if __name__ == "__main__":
    unittest.main()
