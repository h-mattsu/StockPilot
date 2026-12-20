from datetime import date, timedelta
from unittest import TestCase

from stockpilot import event_days as ev

S = [date(2024, 10, 1) + timedelta(days=i) for i in range(90) if (date(2024, 10, 1) + timedelta(days=i)).weekday() < 5]


class EventDaysTest(TestCase):
    def test_reaction_day_follows_the_close_of_the_time(self):
        self.assertEqual(ev.reaction_day(date(2024, 11, 1), "15:00:00", S), date(2024, 11, 4))
        self.assertIsNone(ev.reaction_day(date(2024, 11, 5), "15:00:00", S))
        self.assertEqual(ev.reaction_day(date(2024, 11, 5), "15:30:00", S), date(2024, 11, 6))
        self.assertEqual(ev.reaction_day(date(2024, 11, 5), "08:30:00", S), date(2024, 11, 5))
        self.assertEqual(ev.reaction_day(date(2024, 11, 9), "12:00:00", S), date(2024, 11, 11))

    def test_control_days_avoid_other_results(self):
        self.assertEqual(ev.control_days({S[20]}, S), {S[10], S[30]})
        self.assertEqual(ev.control_days({S[20], S[32]}, S), {S[10], S[22 + 20]})

    def test_difference_needs_both_halves_and_enough_rows(self):
        half = date(2026, 1, 1)
        days = [date(y, m, d) for y in (2025, 2026) for m in range(1, 12) for d in range(1, 11)]
        base = [(d, float(d.day % 2)) for d in days]
        self.assertEqual(ev.difference([(d, 1.0) for d in days], base, half, 2000)["verdict"], "差がある")
        self.assertEqual(ev.difference(base, base, half, 2000)["verdict"], "差を確認できない")
        turned = [(d, 1.0 if d < half else 0.0) for d in days]
        self.assertEqual(ev.difference(turned, base, half, 2000)["verdict"], "差を確認できない")
        self.assertEqual(ev.difference(base[:40], base, half, 2000)["verdict"], "件数不足")
        self.assertEqual(ev.difference([(d, -0.01) for d in days], [], half, 2000)["verdict"], "差がある")

    def test_low_time(self):
        bar = lambda t, low: (t, 10, 10, low, 10, 1.0)
        self.assertEqual(ev.low_time([bar("09:00", 9), bar("10:00", 9)]), "9:30まで")
        self.assertEqual(ev.low_time([bar("09:00", 9), bar("12:30", 8)]), "後場")
