from datetime import date, datetime, timedelta
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from stockpilot import agent_run, forward
from stockpilot.market import JAPAN

from test_forward import CONFIG, FakeSource, ai_for, context_for, news_for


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
            self.assertEqual([p.name for p in files], ["news.json", "ai.json", "decision.json", "seal.json"])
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
            self.assertEqual([p.name for p in files], ["decision.json", "seal.json"])
            self.assertFalse((folder / "ai.json").exists())

    def test_share_copies_views_when_inputs_match(self):
        with tempfile.TemporaryDirectory() as root:
            origin = repo_with_day(root)
            for name, text in (("input.json", '{"input_sha256": "a"}'), ("news.json", "{}"), ("ai.json", "{}"),
                               ("decision.json", "{}"), ("seal.json", "{}")):
                (origin / name).write_text(text)
            target = Path(root, "docs/forward-v2/ledger/2026-12-02")
            target.mkdir(parents=True)
            (target / "input.json").write_text('{"input_sha256": "a"}')
            runner = FakeRunner(target, accept_after=1)
            ok, files = agent_run.share_judgment(root, date(2026, 12, 2), "docs/forward", "docs/forward-v2",
                                                 lambda m: None, runner=runner)
            self.assertTrue(ok)
            self.assertEqual([p.name for p in files], ["news.json", "ai.json", "decision.json", "seal.json"])
            self.assertIn("--root", runner.calls[-1])

    def test_share_refuses_a_different_input(self):
        with tempfile.TemporaryDirectory() as root:
            origin = repo_with_day(root)
            (origin / "input.json").write_text('{"input_sha256": "a"}')
            (origin / "decision.json").write_text("{}")
            (origin / "seal.json").write_text("{}")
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
            (folder / "news.json").write_text("{}")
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


DAY = date(2024, 6, 3)  # FakeSource trades on weekdays: the next session opens 2024-06-04 09:00


def at(day, hour, minute=0, second=0):
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=JAPAN.timezone)


class AgentProcess:
    """Fakes only the child processes. ``forward commit`` runs the real ``forward.commit_day`` in process, with the
    flags the script passes, on a ledger built by the real ``forward.prepare``."""

    def __init__(self, repo, source, agent, clock):
        self.repo, self.source, self.agent, self.clock = Path(repo), source, agent, clock
        self.agent_calls, self.commits = 0, []

    def __call__(self, args, **kwargs):
        if "-p" in args:
            self.agent_calls += 1
            return self.agent(self)
        if "events" in args:
            return subprocess.CompletedProcess(args, 0, json.dumps({"candidates": {}}), "")
        root = args[args.index("--root") + 1]
        allow = "--ai-missing" in args
        self.commits.append(allow)
        try:
            forward.commit_day(self.source, self.repo / root, date.fromisoformat(args[args.index("--date") + 1]),
                               self.clock, allow)
            return subprocess.CompletedProcess(args, 0, "{}", "")
        except ValueError as err:
            return subprocess.CompletedProcess(args, 1, "", f"forward: {err}\n")

    def folder(self, root="docs/forward"):
        return self.repo / root / "ledger" / str(DAY)


def crashes(process):  # exit code 1, nothing written
    return subprocess.CompletedProcess([], 1, "", "API Error: overloaded")


def writes_views(process):
    prepared = json.loads((process.folder() / "input.json").read_text())
    forward.write(process.folder() / "news.json", news_for(DAY, at(DAY, 17, 35)))
    forward.write(process.folder() / "ai.json", ai_for(prepared))
    return subprocess.CompletedProcess([], 0, "ok", "")


class RealCommitTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict("os.environ", {"STOCKPILOT_CLAUDE_BIN": "/bin/claude"})
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo, self.source = Path(self.tmp.name), FakeSource()
        for root in ("docs/forward", "docs/forward-v2"):
            Path(self.repo, root).mkdir(parents=True)
            Path(self.repo, root, "config.json").write_text(json.dumps(CONFIG))
            prepared = forward.prepare(self.source, CONFIG, {}, DAY, at(DAY, 17, 30))
            forward.write(self.repo / root / "ledger" / str(DAY) / "input.json", prepared)
            forward.write(self.repo / root / "ledger" / str(DAY) / "context.json",
                          context_for(prepared, at(DAY, 17, 31)))

    def run_agent(self, agent, times):
        times = list(times)
        clock = lambda: times.pop(0) if len(times) > 1 else times[0]
        process = AgentProcess(self.repo, self.source, agent, clock)
        with mock.patch.object(agent_run, "tdnet_headlines", return_value={}):
            ok, files = agent_run.agent_judgment(self.repo, DAY, "key", lambda m: None, runner=process,
                                                 source=self.source, clock=clock)
        return ok, files, process

    def decision(self, root="docs/forward"):
        path = self.repo / root / "ledger" / str(DAY) / "decision.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_failed_agent_before_21_leaves_the_day_open_for_the_next_run(self):
        ok, files, process = self.run_agent(crashes, [at(DAY, 17, 35)])
        self.assertEqual((ok, files), (False, []))
        self.assertIsNone(self.decision())
        self.assertEqual((process.agent_calls, process.commits), (2, [False, False]))

    def test_views_written_by_the_agent_are_committed(self):
        ok, files, _ = self.run_agent(writes_views, [at(DAY, 17, 35)])
        self.assertTrue(ok)
        self.assertEqual([p.name for p in files], ["news.json", "ai.json", "decision.json", "seal.json"])
        self.assertFalse(self.decision()["ai_missing"])

    def test_only_the_explicit_fallback_from_21_commits_without_ai(self):
        ok, files, process = self.run_agent(crashes, [at(DAY, 21, 0)])
        self.assertEqual((ok, [p.name for p in files]), (False, ["decision.json", "seal.json"]))
        self.assertTrue(self.decision()["ai_missing"])
        self.assertEqual(process.commits, [False, False, True])
        # v2 shares the fallback: it commits ai_missing too, and is not reported as a success.
        process = AgentProcess(self.repo, self.source, crashes, lambda: at(DAY, 21, 1))
        ok, files = agent_run.share_judgment(self.repo, DAY, "docs/forward", "docs/forward-v2", lambda m: None,
                                             runner=process)
        self.assertEqual((ok, [p.name for p in files]), (False, ["decision.json", "seal.json"]))
        self.assertTrue(self.decision("docs/forward-v2")["ai_missing"])

    def test_a_run_started_at_8_59_does_not_publish_after_the_open(self):
        # The agent finishes at 9:00:30; the commit sees the real time and refuses; no second agent starts.
        ok, files, process = self.run_agent(writes_views, [at(DAY + timedelta(days=1), 8, 59),
                                                           at(DAY + timedelta(days=1), 8, 59),
                                                           at(DAY + timedelta(days=1), 9, 0, 30)])
        self.assertEqual((ok, files), (False, []))
        self.assertIsNone(self.decision())
        self.assertEqual(process.agent_calls, 1)


if __name__ == "__main__":
    unittest.main()
