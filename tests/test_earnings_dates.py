from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase

from stockpilot import earnings_dates as ed, watchlist as watch

DAY = date(2026, 12, 29)  # Tuesday; then 12/30, 1/4, 1/5, 1/6
SESSIONS = [date(2026, 12, 30), date(2027, 1, 4), date(2027, 1, 5), date(2027, 1, 6)]


def row(published, when, quarter="3Q"):
    return dict(PubDate=published, SchDate=when, FQName=quarter)


class EarningsDatesTest(TestCase):
    def test_latest_publication_by_the_day(self):
        rows = [row("2026-12-01", "2027-01-05"), row("2026-12-28", "2027-01-12"), row("2026-12-30", "2027-01-04"),
                row("2025-12-01", "2026-01-06"), row("2026-06-04", "2027-05-10", "FY"), row("2026-12-01", "")]
        self.assertEqual(ed.upcoming(rows, date(2026, 12, 27)), date(2027, 1, 5))
        self.assertEqual(ed.upcoming(rows, DAY), date(2027, 1, 12))  # moved; the next move is not known yet
        self.assertEqual(ed.upcoming(rows, date(2026, 12, 30)), date(2027, 1, 4))
        self.assertIsNone(ed.upcoming(rows[:1], date(2027, 1, 6)))

    def test_counted_in_trading_days(self):
        until = lambda when: ed.combine(None, when, DAY, SESSIONS)["sessions_until"]
        self.assertEqual([until(d) for d in (DAY, SESSIONS[0], date(2027, 1, 2), SESSIONS[2], SESSIONS[3])], [0, 1, 2, 3, 4])
        third, fourth = (ed.combine(None, d, DAY, SESSIONS) for d in SESSIONS[2:])
        self.assertTrue(ed.in_plan(third, DAY, 3))  # five weekdays away: the estimate's rule would have missed it
        self.assertFalse(ed.in_plan(dict(estimated_date=SESSIONS[2]), DAY, 3))
        self.assertFalse(ed.in_plan(fourth, DAY, 3))
        self.assertIsNone(ed.in_plan(None, DAY, 3))
        self.assertTrue(ed.in_plan(ed.combine(None, date(2026, 12, 31), DAY), DAY, 3))  # no calendar: weekdays

    def test_the_estimate_stays_for_a_quarter_not_announced(self):
        guess = dict(estimated_date=date(2027, 1, 5), basis="same_quarter_previous_year")
        self.assertIs(ed.combine(guess, None, DAY, SESSIONS), guess)
        self.assertIs(ed.combine(guess, date(2027, 5, 10), DAY, SESSIONS), guess)
        self.assertEqual(ed.combine(guess, date(2027, 1, 20), DAY, SESSIONS)["estimated_date"], date(2027, 1, 20))

    def test_one_request_a_company_and_the_estimate_when_it_fails(self):
        calls, notes = [], []

        def records(path, params):
            calls.append(params["code"])
            if params["code"] == "20000":
                raise OSError("x")
            return iter([row("2026-12-01", "2027-01-05")])

        source = SimpleNamespace(records=records, calendar=lambda start, end: {
            start + timedelta(days=k): start + timedelta(days=k) in SESSIONS for k in range((end - start).days + 1)})
        dates, guess = ed.Dates(source, DAY, notes.append), dict(estimated_date=date(2027, 2, 1))
        self.assertEqual([dates.apply("10000", guess)["sessions_until"] for _ in range(2)], [3, 3])
        self.assertEqual((dates.apply("20000", guess), calls, len(notes)), (guess, ["10000", "20000"], 1))
        entry = watch.Entry.from_json(dict(
            code="10000", name="N", added_on="2026-12-01", buy=dict(at_or_below=1000), reasons=["r"],
            cancel=dict(below=900, until="2027-01-29"), plan=dict(target_pct=1.0, stop_pct=-3.0, max_sessions=3)))
        judged = watch.evaluate(entry, DAY, [(DAY, 990.0, 990.0)], 1, set(), dates.apply("10000", guess))
        self.assertEqual((judged["earnings_in_plan"], judged["earnings_announced"]), (True, True))
