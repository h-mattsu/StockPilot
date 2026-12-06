import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "daily_record.py"
spec = importlib.util.spec_from_file_location("daily_record", SCRIPT)
daily_record = importlib.util.module_from_spec(spec)
spec.loader.exec_module(daily_record)


class LoadEnvFileTests(unittest.TestCase):
    def test_env_file_replaces_stale_container_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text('# comment\nJQUANTS_API_KEY="new"\nEMPTY=\nDATABASE_URL=postgresql://localhost/x\n',
                            encoding="utf-8")
            stale = {"JQUANTS_API_KEY": "old", "DATABASE_URL": "postgresql://db/x"}
            with mock.patch.dict(os.environ, stale, clear=True):
                daily_record.load_env_file(path)
                self.assertEqual(os.environ["JQUANTS_API_KEY"], "new")
                self.assertEqual(os.environ["DATABASE_URL"], "postgresql://db/x")
                self.assertNotIn("EMPTY", os.environ)

    def test_missing_file_changes_nothing(self):
        with mock.patch.dict(os.environ, {"JQUANTS_API_KEY": "old"}, clear=True):
            daily_record.load_env_file(Path("/nonexistent/.env"))
            self.assertEqual(os.environ["JQUANTS_API_KEY"], "old")


class SupplyWindowTests(unittest.TestCase):
    def test_last_sessions_are_left_until_published(self):
        from datetime import date, timedelta
        days = [date(2026, 11, 2) + timedelta(days=i) for i in range(30)]
        start, end = daily_record.supply_window(days, lag=2, span=10)
        self.assertEqual(end, days[-3])
        self.assertEqual(start, days[-12])
        self.assertEqual(daily_record.supply_window(days[:5], lag=2, span=10), (days[0], days[2]))
        self.assertIsNone(daily_record.supply_window(days[:2], lag=2, span=10))


if __name__ == "__main__":
    unittest.main()
