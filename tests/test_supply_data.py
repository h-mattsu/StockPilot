from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from stockpilot import supply_data, swing_data


class FakeSource:
    def __init__(self):
        self.calls = []

    def records(self, path, params):
        self.calls.append((path, params))
        if path == "/equities/master":
            return iter([{"Code": "72030", "S33": "3700"}])
        if path == "/markets/margin-interest" and params["date"] == "2017-01-05":
            return iter([])
        return iter([{"Date": next(iter(params.values())), "LongVol": Decimal("94400.0")}])


class SupplyDataTests(unittest.TestCase):
    def test_fetch_saves_each_session_once_including_empty_ones(self):
        days = [date(2017, 1, 5), date(2017, 1, 6)]
        with tempfile.TemporaryDirectory() as root:
            source = FakeSource()
            made = supply_data.fetch(source, root, days, ("margin", "short_positions"), log=lambda m: None)
            self.assertEqual(made, 5)  # one master and two sessions for each of two datasets
            self.assertEqual(supply_data.read(root, "margin", date(2017, 1, 5)), [])
            self.assertEqual(supply_data.read(root, "margin", date(2017, 1, 6)),
                             [{"Date": "2017-01-06", "LongVol": "94400.0"}])
            self.assertIn(("/markets/short-sale-report", {"disc_date": "2017-01-06"}), source.calls)
            self.assertIsNone(supply_data.read(root, "fins_summary", date(2017, 1, 6)))
            again = FakeSource()
            self.assertEqual(supply_data.fetch(again, root, days, ("margin",), log=lambda m: None), 0)
            self.assertEqual(again.calls, [])

    def test_sessions_come_from_the_bar_cache(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "sessions.json").write_text(json.dumps(["2017-01-05", "2017-01-06", "2017-01-10"]))
            self.assertEqual(supply_data.sessions_from(root, date(2017, 1, 6)), [date(2017, 1, 6), date(2017, 1, 10)])


class BackfillTests(unittest.TestCase):
    def test_backfill_requests_sessions_before_the_cache(self):
        class Source:
            def __init__(self):
                self.requested = []

            def calendar(self, start, end):
                self.requested.append(start)
                return {}

            def records(self, path, params):
                return iter([])

        with tempfile.TemporaryDirectory() as root:
            Path(root, "sessions.json").write_text(json.dumps(["2021-12-01", "2026-12-04"]))
            source = Source()
            swing_data.fetch(source, root, date(2016, 12, 6), date(2026, 12, 4), log=lambda m: None)
            swing_data.fetch(source, root, date(2016, 12, 6), date(2026, 12, 4), log=lambda m: None, backfill=True)
            self.assertEqual(source.requested, [date(2026, 12, 4), date(2016, 12, 6)])
            self.assertEqual(json.loads(Path(root, "sessions.json").read_text()), ["2021-12-01", "2026-12-04"])


if __name__ == "__main__":
    unittest.main()
