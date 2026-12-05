from datetime import date, datetime
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from stockpilot import agent_run
from stockpilot.market import JAPAN


class Calendar:
    def calendar(self, start, end):
        return {date(2026, 12, 3): True, date(2026, 12, 4): True}


def repo_with_day(root):
    folder = Path(root, "docs/forward/ledger/2026-12-02")
    folder.mkdir(parents=True)
    (folder / "input.json").write_text("{}")
    (folder / "context.json").write_text("{}")
    Path(root, "docs/forward/config.json").write_text(json.dumps({"universe": {"65010": {"peer": "65030"}}}))
    return folder


class FakeRunner:
    """Plays the agent (writes news/ai) and forward commit (accepts after ``accept_after`` checks)."""

    def __init__(self, folder, accept_after):
        self.folder, self.accept_after, self.checks, self.agent_calls, self.calls = folder, accept_after, 0, [], []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if "-p" in args:
            self.agent_calls.append(args)
            (self.folder / "news.json").write_text("{}")
            (self.folder / "ai.json").write_text("{}")
            return subprocess.CompletedProcess(args, 0, "ok", "")
        if "events" in args:
            return subprocess.CompletedProcess(args, 0, json.dumps({"candidates": {}}), "")
        self.checks += 1
        if self.checks >= self.accept_after:
            (self.folder / "decision.json").write_text("{}")
            return subprocess.CompletedProcess(args, 0, "{}", "")
        return subprocess.CompletedProcess(args, 1, "", "forward: 根拠IDが不正です")


EVENING = datetime(2026, 12, 2, 17, 35, tzinfo=JAPAN.timezone)


class AgentRunTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict("os.environ", {"STOCKPILOT_CLAUDE_BIN": "/bin/claude"})
        patch.start()
        self.addCleanup(patch.stop)

    def run_agent(self, root, runner, now=EVENING):
        with mock.patch.object(agent_run, "tdnet_headlines", return_value={}):
            return agent_run.agent_judgment(root, date(2026, 12, 2), "key", lambda m: None, now=now,
                                            runner=runner, source=Calendar())

    def test_accepted_on_first_try(self):
        with tempfile.TemporaryDirectory() as root:
            folder = repo_with_day(root)
            runner = FakeRunner(folder, accept_after=1)
            ok, files = self.run_agent(root, runner)
            self.assertTrue(ok)
            self.assertEqual([p.name for p in files], ["news.json", "ai.json", "decision.json"])
            self.assertEqual(len(runner.agent_calls), 1)

    def test_error_is_fed_back_once(self):
        with tempfile.TemporaryDirectory() as root:
            folder = repo_with_day(root)
            runner = FakeRunner(folder, accept_after=2)
            ok, _ = self.run_agent(root, runner)
            self.assertTrue(ok)
            self.assertEqual(len(runner.agent_calls), 2)
            self.assertIn("根拠IDが不正です", runner.agent_calls[1][2])

    def test_rejected_files_move_out_of_the_ledger(self):
        with tempfile.TemporaryDirectory() as root:
            folder = repo_with_day(root)
            ok, files = self.run_agent(root, FakeRunner(folder, accept_after=99))
            self.assertEqual((ok, files), (False, []))
            self.assertFalse((folder / "ai.json").exists())
            self.assertTrue(Path(root, "data/agent-rejected/2026-12-02-1735/ai.json").exists())

    def test_last_try_of_the_day_commits_without_ai(self):
        with tempfile.TemporaryDirectory() as root:
            folder = repo_with_day(root)
            runner = FakeRunner(folder, accept_after=3)  # both agent tries rejected, the ai_missing commit passes
            ok, files = self.run_agent(root, runner, now=datetime(2026, 12, 2, 21, 0, tzinfo=JAPAN.timezone))
            self.assertFalse(ok)
            self.assertEqual([p.name for p in files], ["decision.json"])
            self.assertFalse((folder / "ai.json").exists())

    def test_share_copies_views_when_inputs_match(self):
        with tempfile.TemporaryDirectory() as root:
            origin = repo_with_day(root)
            for name, text in (("input.json", '{"input_sha256": "a"}'), ("news.json", "{}"), ("ai.json", "{}"),
                               ("decision.json", "{}")):
                (origin / name).write_text(text)
            target = Path(root, "docs/forward-v2/ledger/2026-12-02")
            target.mkdir(parents=True)
            (target / "input.json").write_text('{"input_sha256": "a"}')
            runner = FakeRunner(target, accept_after=1)
            ok, files = agent_run.share_judgment(root, date(2026, 12, 2), "docs/forward", "docs/forward-v2",
                                                 lambda m: None, runner=runner)
            self.assertTrue(ok)
            self.assertEqual([p.name for p in files], ["news.json", "ai.json", "decision.json"])
            self.assertIn("--root", runner.calls[-1])

    def test_share_refuses_a_different_input(self):
        with tempfile.TemporaryDirectory() as root:
            origin = repo_with_day(root)
            (origin / "input.json").write_text('{"input_sha256": "a"}')
            (origin / "decision.json").write_text("{}")
            target = Path(root, "docs/forward-v2/ledger/2026-12-02")
            target.mkdir(parents=True)
            (target / "input.json").write_text('{"input_sha256": "b"}')
            ok, files = agent_run.share_judgment(root, date(2026, 12, 2), "docs/forward", "docs/forward-v2",
                                                 lambda m: None, runner=FakeRunner(target, accept_after=1))
            self.assertEqual((ok, files), (False, []))

    def test_no_agent_after_the_next_open(self):
        with tempfile.TemporaryDirectory() as root:
            folder = repo_with_day(root)
            runner = FakeRunner(folder, accept_after=1)
            ok, _ = self.run_agent(root, runner, now=datetime(2026, 12, 3, 9, 5, tzinfo=JAPAN.timezone))
            self.assertFalse(ok)
            self.assertEqual(runner.agent_calls, [])

    def test_existing_ai_file_is_committed_without_the_agent(self):
        with tempfile.TemporaryDirectory() as root:
            folder = repo_with_day(root)
            (folder / "ai.json").write_text("{}")
            runner = FakeRunner(folder, accept_after=1)
            ok, _ = self.run_agent(root, runner)
            self.assertTrue(ok)
            self.assertEqual(runner.agent_calls, [])

    def test_symlinked_ledger_allows_both_the_link_and_the_real_folder(self):
        args = agent_run.tool_args("docs/forward/ledger/2026-12-02", "records/forward/ledger/2026-12-02")
        allowed = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        self.assertIn("Edit(./docs/forward/ledger/2026-12-02/**)", allowed)
        self.assertIn("Edit(./records/forward/ledger/2026-12-02/**)", allowed)
        same = agent_run.tool_args("docs/forward/ledger/2026-12-02", "docs/forward/ledger/2026-12-02")
        self.assertEqual(sum(a.startswith("Edit(") for a in same), 1)

    def test_tools_have_no_shell_and_write_only_the_day_folder(self):
        args = agent_run.tool_args("docs/forward/ledger/2026-12-02")
        allowed = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        denied = args[args.index("--disallowedTools") + 1:args.index("--permission-mode")]
        self.assertIn("Edit(./docs/forward/ledger/2026-12-02/**)", allowed)
        self.assertNotIn("Bash", " ".join(allowed))
        self.assertIn("Bash", denied)
        self.assertIn("Read(**/.env)", denied)

    def test_newest_bundled_binary_wins(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict("os.environ", {"STOCKPILOT_CLAUDE_BIN": ""}):
            for version in ("2.1.99", "2.1.334", "2.1.333"):
                path = Path(home, f".vscode-server/extensions/anthropic.claude-code-{version}-linux-arm64"
                                 "/resources/native-binary/claude")
                path.parent.mkdir(parents=True)
                path.write_text("")
            self.assertIn("2.1.334", agent_run.claude_binary(home))


if __name__ == "__main__":
    unittest.main()
