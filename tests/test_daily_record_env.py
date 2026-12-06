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


if __name__ == "__main__":
    unittest.main()
