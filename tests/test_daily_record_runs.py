"""daily_record.main on throwaway code and records repositories: what a stopped or doubled run leaves behind."""

from datetime import date, datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import daily_record as dr  # noqa: E402
from stockpilot import forward  # noqa: E402
from stockpilot.market import JAPAN  # noqa: E402

from test_forward import CONFIG, FakeSource, ai_for, news_for  # noqa: E402

DAY = date(2024, 6, 3)  # the next session opens 2024-06-04 09:00


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=JAPAN.timezone)


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.repo, self.records = base / "code", base / "records"
        self.source = FakeSource()
        self.records.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "test")
        for name in ("forward", "forward-v2"):
            (self.records / name / "ledger").mkdir(parents=True)
            (self.repo / "docs" / name).mkdir(parents=True)
            (self.repo / "docs" / name / "ledger").symlink_to(self.records / name / "ledger")
            (self.repo / "docs" / name / "config.json").write_text(json.dumps(CONFIG))
        for name in ("screen-ledger", "swing-ledger"):
            (self.records / name).mkdir()
            (self.records / name / f"{DAY}.json").write_text("{}\n")  # recorded and committed earlier
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.agent = mock.Mock(return_value=(False, []))
        self.share = mock.Mock(return_value=(False, []))

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.records, capture_output=True, text=True)

    def folder(self, root="forward"):
        return self.records / root / "ledger" / str(DAY)

    def committed(self):
        return set(self.git("ls-files").stdout.split())

    def pending(self):
        return {line[3:] for line in self.git("status", "--porcelain", "--untracked-files=all").stdout.splitlines()}

    def ledger_day(self, root="forward", decide=True, at_time=None):
        """Files a run saved for DAY in one ledger root (the real prepare and commit)."""
        ledger_root = self.repo / "docs" / root
        prepared = forward.prepare(self.source, CONFIG, {}, DAY, at(DAY, 17, 30))
        forward.write(ledger_root / "ledger" / str(DAY) / "input.json", prepared)
        forward.write(ledger_root / "ledger" / str(DAY) / "context.json",
                      dict(input_sha256=prepared["input_sha256"], calendar={"events": []}))
        forward.write(ledger_root / "ledger" / str(DAY) / "news.json", news_for(DAY, at(DAY, 17, 35)))
        forward.write(ledger_root / "ledger" / str(DAY) / "ai.json", ai_for(prepared))
        if decide:
            forward.commit_day(self.source, ledger_root, DAY, lambda: at_time or at(DAY, 17, 40))
        return prepared

    def main(self, now):
        source = self.source

        class Calendar:
            def __init__(self, *args, **kwargs):
                pass

            def calendar(self, start, end):
                return source.calendar(start, end)

        clock = mock.Mock(wraps=datetime)
        clock.now = lambda tz=None: now
        with mock.patch.multiple(dr, REPO=self.repo, RECORDS=self.records, SCREEN=self.records / "screen-ledger",
                                 SWING=self.records / "swing-ledger", LOCK=self.repo / "data/daily_record.lock",
                                 JQuantsMarketData=Calendar, load_env_file=lambda: None, datetime=clock,
                                 SWING_START=DAY, agent_judgment=self.agent, share_judgment=self.share,
                                 due_days=lambda *a: [], cli=mock.Mock(return_value=True),
                                 update_supply_cache=lambda: None), \
                mock.patch.dict("os.environ", {"JQUANTS_API_KEY": "key"}):
            return dr.main()

    def test_files_saved_before_the_git_commit_are_collected_by_the_next_run(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
        self.assertEqual(len(self.pending()), 10)
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        self.assertEqual(self.pending(), set())
        self.assertIn(f"forward/ledger/{DAY}/decision.json", self.committed())
        self.assertIn(f"forward-v2/ledger/{DAY}/ai.json", self.committed())
        self.agent.assert_not_called()  # the day is already decided

    def test_after_the_open_saved_files_are_still_committed_but_nothing_new_is_made(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
        self.assertEqual(self.main(at(DAY.replace(day=4), 9, 5)), 0)
        self.assertEqual(self.pending(), set())
        self.agent.assert_not_called()

    def test_files_changed_after_the_decision_are_not_committed(self):
        prepared = self.ledger_day("forward")
        self.ledger_day("forward-v2")
        forward.write(self.folder() / "ai.json", ai_for(prepared, view="avoid"))
        self.assertEqual(self.main(at(DAY, 21, 0)), 1)
        self.assertNotIn(f"forward/ledger/{DAY}/decision.json", self.committed())
        self.assertIn(f"forward-v2/ledger/{DAY}/decision.json", self.committed())

    def test_a_truncated_file_from_a_stopped_write_is_not_committed(self):
        self.ledger_day("forward")
        self.ledger_day("forward-v2")
        text = (self.folder() / "decision.json").read_text()
        (self.folder() / "decision.json").write_text(text[: len(text) // 2])  # written before atomic publishing
        self.assertEqual(self.main(at(DAY, 21, 0)), 1)
        self.assertNotIn(f"forward/ledger/{DAY}/decision.json", self.committed())
        (self.folder() / "decision.json").write_text("{}\n")  # parses, but is not a decision
        self.assertEqual(self.main(at(DAY, 21, 0)), 1)
        self.assertNotIn(f"forward/ledger/{DAY}/decision.json", self.committed())

    def test_a_day_without_decision_commits_its_input_and_leaves_news_and_ai(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root, decide=False)
        self.assertEqual(self.main(at(DAY, 17, 50)), 1)  # the mocked agent did not finish
        self.assertIn(f"forward/ledger/{DAY}/input.json", self.committed())
        self.assertIn(f"forward/ledger/{DAY}/context.json", self.committed())
        self.assertEqual({p for p in self.pending() if p.startswith("forward/")},
                         {f"forward/ledger/{DAY}/news.json", f"forward/ledger/{DAY}/ai.json"})
        self.agent.assert_called_once()

    def test_a_second_run_of_the_same_day_does_nothing(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
        held = dr.single_run(self.repo / "data/daily_record.lock")
        self.addCleanup(held.close)
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        self.assertEqual(len(self.pending()), 10)  # untouched; the running one commits them


if __name__ == "__main__":
    unittest.main()
