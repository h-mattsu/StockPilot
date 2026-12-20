from datetime import date, timedelta
import json
from pathlib import Path
from unittest import TestCase

from stockpilot import announce_days as an

FOLDER = Path(__file__).parent.parent / "docs/analysis/mini-swing"


class AnnounceDaysTest(TestCase):
    def test_boj_is_the_same_session_and_a_us_release_the_next(self):
        sessions = [date(2026, 5, 1), date(2026, 5, 7), date(2026, 5, 8), date(2026, 5, 11)]
        got = an.sessions_of(sessions, [date(2026, 5, 7), date(2026, 5, 6)],
                             dict(fomc=[date(2026, 5, 1), date(2026, 4, 29)], us_jobs=[date(2026, 5, 8)], us_cpi=[date(2026, 5, 11)]))
        self.assertEqual(got, {"日銀": {date(2026, 5, 7)}, "FOMC": {date(2026, 5, 7)}, "雇用統計": {date(2026, 5, 11)}, "CPI": set()})

    def test_saved_dates_are_weekdays_in_order(self):
        saved = json.loads((FOLDER / "us-release-dates.json").read_text())
        for key, n in (("fomc", 78), ("us_jobs", 22), ("us_cpi", 22)):
            days = [date.fromisoformat(d) for d in saved[key]]
            self.assertEqual((len(days), days), (n, sorted(set(days))))
            self.assertTrue(all(d.weekday() < 5 for d in days))
            self.assertTrue(all(b - a > timedelta(days=12) for a, b in zip(days, days[1:])))
