"""daily_record.main on throwaway code and records repositories: what a stopped or doubled run leaves behind."""

from datetime import date, datetime
import json
import os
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

from test_forward import CONFIG, FakeSource, ai_for, context_for, news_for  # noqa: E402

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
        forward.write(ledger_root / "ledger" / str(DAY) / "context.json", context_for(prepared, at(DAY, 17, 31)))
        forward.write(ledger_root / "ledger" / str(DAY) / "news.json", news_for(DAY, at(DAY, 17, 35)))
        forward.write(ledger_root / "ledger" / str(DAY) / "ai.json", ai_for(prepared))
        if decide:
            forward.commit_day(self.source, ledger_root, DAY, lambda: at_time or at(DAY, 17, 40))
        return prepared

    def main(self, now):
        source = self.source

        class Calendar:  # J-Quants: the same fake market as the ledger days were built from
            def __init__(self, *args, **kwargs):
                pass

            def __getattr__(self, name):
                return getattr(source, name)

        clock = mock.Mock(wraps=datetime)
        clock.now = lambda tz=None: now
        with mock.patch.multiple(dr, REPO=self.repo, RECORDS=self.records, SCREEN=self.records / "screen-ledger",
                                 SWING=self.records / "swing-ledger",
                                 JQuantsMarketData=Calendar, load_env_file=lambda: None, datetime=clock,
                                 SWING_START=DAY, agent_judgment=self.agent, share_judgment=self.share,
                                 due_days=lambda *a: [], HOLDINGS=self.repo / "data" / "holdings",
                                 cli=mock.Mock(return_value=True),
                                 update_supply_cache=lambda: None), \
                mock.patch.dict("os.environ", {"JQUANTS_API_KEY": "key"}):
            return dr.main()

    def test_files_saved_before_the_git_commit_are_collected_by_the_next_run(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
        self.assertEqual(len(self.pending()), 12)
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
        # v2 took its views from v1, which no longer checks out: it cannot be shown to match, so it waits too
        self.assertNotIn(f"forward-v2/ledger/{DAY}/decision.json", self.committed())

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
        held = dr.single_run(self.records / ".git" / "stockpilot-daily-record.lock")  # another checkout's run
        self.addCleanup(held.close)
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        self.assertEqual(len(self.pending()), 12)  # untouched; the running one commits them


class GuardTests(Run):
    """Second review: tracked files changed by hand, git failures, leftovers and decisions that were never sealed."""

    def test_a_changed_or_deleted_recorded_file_stops_every_commit(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        path = self.folder() / "decision.json"
        decision = json.loads(path.read_text())
        plan = decision["strategies"]["buy_and_hold"]
        code = next(iter(plan["target_shares"]))
        plan["target_shares"][code], plan["actions"][code] = "0", "cash_wait"
        path.write_text(json.dumps(decision))
        (self.records / "swing-ledger" / "2024-06-04.json").write_text("{}\n")  # something new to commit
        self.assertEqual(self.main(at(DAY.replace(day=4), 21, 0)), 1)
        self.assertNotIn("swing-ledger/2024-06-04.json", self.committed())
        self.git("checkout", "--", ".")
        (self.folder("forward-v2") / "news.json").unlink()
        self.assertEqual(self.main(at(DAY.replace(day=4), 21, 0)), 1)
        self.assertNotIn("swing-ledger/2024-06-04.json", self.committed())

    def test_a_renamed_recorded_file_is_seen_with_its_source(self):
        self.ledger_day("forward")
        self.ledger_day("forward-v2")
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        self.git("mv", f"forward/ledger/{DAY}/ai.json", f"forward/ledger/{DAY}/ai-old.json")
        with mock.patch.multiple(dr, REPO=self.repo, RECORDS=self.records, SCREEN=self.records / "screen-ledger",
                                 SWING=self.records / "swing-ledger"):
            status = dr.records_status()
            self.assertEqual(status[(self.folder() / "ai.json").resolve()], "R ")
            self.assertEqual(dr.tampered(status), [f"forward/ledger/{DAY}/ai-old.json (R)",
                                                   f"forward/ledger/{DAY}/ai.json (R)"])

    def test_a_failing_git_status_stops_the_run(self):
        self.ledger_day("forward")
        failed = subprocess.CompletedProcess([], 128, "", "fatal: not a git repository")
        with mock.patch.object(dr, "git", return_value=failed):
            self.assertEqual(self.main(at(DAY, 21, 0)), 1)
        self.assertNotIn(f"forward/ledger/{DAY}/decision.json", self.committed())

    def test_leftover_temporary_files_are_removed(self):
        self.ledger_day("forward")
        self.ledger_day("forward-v2")
        stray = self.folder() / ".decision.json.x1y2.tmp"
        stray.write_text('{"half')
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        self.assertFalse(stray.exists())
        self.assertEqual(self.pending(), set())

    def test_an_unsealed_decision_is_sealed_before_the_open(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
            (self.folder(root) / "seal.json").unlink()  # the run was killed between the two files
        self.assertEqual(self.main(at(DAY, 21, 0)), 0)
        self.assertIn(f"forward/ledger/{DAY}/seal.json", self.committed())
        self.assertEqual(forward.check_day(self.repo / "docs/forward", DAY, DAY.replace(day=4))["status"],
                         "confirmed")

    def test_an_unsealed_decision_found_after_the_open_stays_unconfirmed(self):
        for root in ("forward", "forward-v2"):
            self.ledger_day(root)
            (self.folder(root) / "seal.json").unlink()
        self.assertEqual(self.main(at(DAY.replace(day=4), 9, 5)), 0)
        self.assertEqual(self.pending(), set())
        self.assertIn(f"forward/ledger/{DAY}/input.json", self.committed())
        self.assertNotIn(f"forward/ledger/{DAY}/decision.json", self.committed())
        moved = self.repo / "data/agent-rejected" / f"{DAY}-unsealed-docs-forward"
        self.assertEqual(sorted(p.name for p in moved.iterdir()), ["ai.json", "decision.json", "news.json"])
        self.assertEqual(forward.check_day(self.repo / "docs/forward", DAY, DAY.replace(day=4))["status"],
                         "unconfirmed")

    def test_a_broken_input_is_not_committed(self):
        self.folder().mkdir(parents=True)
        (self.folder() / "input.json").write_text("{")
        self.assertEqual(self.main(at(DAY, 21, 0)), 1)
        self.assertNotIn(f"forward/ledger/{DAY}/input.json", self.committed())


class CommitCheckTests(Run):
    """Third review: the bytes committed are the bytes checked, and a shared day must match the first root."""

    def patched(self):
        return mock.patch.multiple(dr, REPO=self.repo, RECORDS=self.records, SCREEN=self.records / "screen-ledger",
                                   SWING=self.records / "swing-ledger")

    def test_the_checked_bytes_are_committed_and_a_later_change_stops_the_next_run(self):  # 4th review 1
        path = self.records / "swing-ledger" / "2024-06-04.json"
        path.write_text('{"checked": true}\n')
        checked = {path: path.read_bytes()}
        path.write_text('{"checked": false}\n')  # another writer, after the check
        with self.patched():
            self.assertTrue(dr.commit([path], ["2024-06-04"], checked))
            self.assertEqual(self.git("show", "HEAD:swing-ledger/2024-06-04.json").stdout, '{"checked": true}\n')
            self.assertEqual(dr.tampered(dr.records_status()), ["swing-ledger/2024-06-04.json (M)"])
        self.assertEqual(self.main(at(DAY, 21, 0)), 1)  # stops: nothing committed, nothing pushed

    def test_a_commit_is_refused_when_the_branch_moved_meanwhile(self):
        path = self.records / "swing-ledger" / "2024-06-04.json"
        path.write_text("{}\n")
        real = dr.git

        def racing(*args):
            if args[:1] == ("update-ref",):  # another commit lands between building and moving the branch
                (self.records / "other.txt").write_text("x")
                real("add", "other.txt")
                real("commit", "-q", "-m", "other")
            return real(*args)
        with self.patched(), mock.patch.object(dr, "git", side_effect=racing):
            self.assertFalse(dr.commit([path], ["2024-06-04"], {}))
        self.assertNotIn("swing-ledger/2024-06-04.json", self.committed())

    def test_a_v2_day_that_differs_from_v1_is_not_collected(self):
        prepared = self.ledger_day("forward")
        root = self.repo / "docs" / "forward-v2"
        forward.write(root / "ledger" / str(DAY) / "input.json", prepared)
        forward.write(root / "ledger" / str(DAY) / "context.json", context_for(prepared, at(DAY, 17, 31)))
        forward.write(root / "ledger" / str(DAY) / "news.json", news_for(DAY, at(DAY, 17, 35)))
        forward.write(root / "ledger" / str(DAY) / "ai.json", ai_for(prepared, view="avoid"))  # its own views
        forward.commit_day(self.source, root, DAY, lambda: at(DAY, 17, 40))
        self.assertEqual(self.main(at(DAY, 21, 0)), 1)
        self.assertIn(f"forward/ledger/{DAY}/decision.json", self.committed())
        self.assertNotIn(f"forward-v2/ledger/{DAY}/decision.json", self.committed())

    def scored(self, folder, key, day):
        path = self.records / folder / "scorecard.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({key: day}))

    def test_only_old_scorecards_are_scored_and_only_they_are_committed(self):
        ready = [date(2024, 6, d) for d in (3, 4, 5, 6, 7, 10)]
        for folder, key, _ in dr.SCORECARDS:
            self.scored(folder, key, "2024-06-04")  # 4 sessions ago
        self.scored("screen-ledger", "scored_through", "2024-06-03")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "cards")
        (self.records / "forward" / "ledger" / "other.json").write_text("{}")

        def cli(*args):
            self.scored("screen-ledger", "scored_through", args[-1])
            return True
        with mock.patch.multiple(dr, REPO=self.repo, RECORDS=self.records, cli=mock.Mock(side_effect=cli)):
            self.assertTrue(dr.update_scorecards(ready))
            dr.cli.assert_called_once_with("screen-ledger", "score", "--date", "2024-06-10")
        self.assertEqual(self.pending(), {"forward/ledger/other.json"})
        self.assertIn("採点 2024-06-10", self.git("log", "-1", "--format=%s").stdout)

    def test_the_forward_order_check_is_scored_without_a_date(self):
        ready = [date(2024, 6, d) for d in (3, 4, 5, 6, 7, 10)]
        for folder, key, _ in dr.SCORECARDS:
            self.scored(folder, key, "2024-06-10")
        self.scored("mini-swing-f1", "data_through", "2024-06-03")
        with mock.patch.multiple(dr, REPO=self.repo, RECORDS=self.records, cli=mock.Mock(return_value=True)):
            dr.update_scorecards(ready)
            dr.cli.assert_called_once_with("mini-swing", "--version", "f1", "--out", "records/mini-swing-f1")


if __name__ == "__main__":
    unittest.main()


class IntradayTests(unittest.TestCase):
    def at(self, hour, minute, day=21):
        return datetime(2026, 12, day, hour, minute, tzinfo=JAPAN.timezone)

    def test_only_weekday_sessions(self):
        self.assertEqual([dr.in_session(self.at(*t)) for t in ((8, 59), (9, 0), (15, 31), (15, 45), (10, 0, 20))],
                         [False, True, True, False, False])

    def test_page_is_made_once_per_disclosure_and_again_after_a_failure(self):
        from stockpilot import morning_news as mn

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reports, watch = root / "holdings" / "reports", root / "watch"
            reports.mkdir(parents=True)
            watch.mkdir()
            (watch / "2026-12-18-doc.md").write_text("x")
            (watch / "doc.json").write_text("{}")
            row = dict(published_at="2026-12-21T13:00:00+09:00", title="業績予想の修正", hold=True)
            saved = dict(status="ok", date="2026-12-21", previous_session="2026-12-18", checked_at="2026-12-21T13:05:00+09:00", rows={"1000": [row]}, unread=[])
            mn.path(reports, "2026-12-21").write_text(json.dumps(saved))
            mn.save_state(reports, "2026-12-21", dict(page=mn.important(dict(saved, rows={})), failed=0))
            with mock.patch.multiple(dr, HOLDINGS=root / "holdings", WATCH=watch), \
                    mock.patch.object(dr, "cli", return_value=True) as cli, \
                    mock.patch.object(dr, "publish_watch_page", side_effect=[False, True]) as publish:
                dr.intraday_page(self.at(16, 0))
                self.assertEqual(cli.call_count, 0)
                for minute in (15, 30, 45):
                    dr.intraday_page(self.at(13, minute))
            cli.assert_called_with("watch-page", "--date", "2026-12-18")
            self.assertEqual(publish.call_count, 2)

    def test_intraday_page_also_tracks_changed_orders_and_a_stopped_check(self):
        from stockpilot import morning_news as mn

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reports = root / "holdings" / "reports"
            reports.mkdir(parents=True)
            page = root / "2026-12-18-doc.md"
            page.write_text("x")
            os.utime(page, (1, 1))
            saved = dict(status="ok", date="2026-12-21", previous_session="2026-12-18",
                         checked_at="2026-12-21T08:40:00+09:00", rows={}, unread=[])
            mn.path(reports, saved["date"]).write_text(json.dumps(saved))
            with mock.patch.multiple(dr, HOLDINGS=reports.parent, WATCH=root), mock.patch.object(dr, "cli") as cli:
                dr.intraday_page(self.at(9, 0))
                cli.assert_not_called()
                (root / "stockorder(JP)_20261221.csv").touch()
                dr.intraday_page(self.at(9, 15))
                cli.assert_called_once_with("watch-page", "--date", "2026-12-18")
                cli.return_value = False
                dr.intraday_check(self.at(9, 30))
                self.assertEqual(mn.saved_check(reports, saved["date"])["status"], "failed")
                self.assertTrue(mn.page_due(reports, saved["date"]))

    def test_page_is_renewed_after_an_announced_check_without_any_disclosure(self):
        from stockpilot import morning_news as mn

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reports, watch = root / "holdings" / "reports", root / "watch"
            reports.mkdir(parents=True)
            watch.mkdir()
            page = watch / "2026-12-18-doc.md"
            report = dict(date="2026-12-18", checked_at="2026-12-18T17:30:00+09:00", positions=[])

            def check(clock):
                saved = dict(status="ok", date="2026-12-21", previous_session="2026-12-18", codes=[], held=[], names={},
                             checked_at=f"2026-12-21T{clock}:05+09:00", rows={}, unread=[])
                mn.path(reports, "2026-12-21").write_text(json.dumps(saved))
                return saved

            def cli(*args):
                page.write_text("\n".join(mn.banner(mn.saved_check(reports, "2026-12-21"), report, [date(2026, 12, 21)])))
                return True

            mn.save_state(reports, "2026-12-21", dict(page=mn.important(check("08:40")), failed=0))
            cli()
            made = []
            with mock.patch.multiple(dr, HOLDINGS=root / "holdings", WATCH=watch), \
                    mock.patch.object(dr, "cli", side_effect=cli) as run:
                (watch / "doc.json").write_text("{}")
                with mock.patch.object(dr, "publish_watch_page", side_effect=[False, True, True]) as publish:
                    for clock in ("11:45", "12:00", "12:15", "12:30", "14:30", "14:45"):
                        check(clock)
                        before = publish.call_count
                        dr.intraday_page(self.at(*map(int, clock.split(":"))))
                        made += [clock] * (publish.call_count - before)
            self.assertEqual(made, ["12:00", "12:15", "14:30"])  # 12:00 failed and was retried; then quiet
            self.assertEqual(run.call_count, 3)


class HoldingsHookTests(unittest.TestCase):
    def test_runs_once_per_session_only_with_a_holdings_file(self):
        import tempfile
        from datetime import date
        from pathlib import Path
        from unittest.mock import patch
        daily = dr
        folder = Path(tempfile.mkdtemp())
        with patch.object(daily, "HOLDINGS", folder), patch.object(daily, "cli") as cli:
            daily.check_holdings(date(2026, 12, 9))
            cli.assert_not_called()
            (folder / "holdings.json").write_text("{}")
            daily.check_holdings(None)
            daily.check_holdings(date(2026, 12, 9))
            cli.assert_called_once_with("holdings", "check", "--date", "2026-12-09")
            (folder / "reports").mkdir(exist_ok=True)
            (folder / "reports" / "2026-12-09.json").write_text("{}")
            daily.check_holdings(date(2026, 12, 9))
            self.assertEqual(cli.call_count, 1)

    def test_the_top20_runs_before_the_check_once(self):
        folder = Path(tempfile.mkdtemp())
        with mock.patch.object(dr, "HOLDINGS", folder), mock.patch.object(dr, "cli") as cli:
            dr.check_top20(date(2026, 12, 16))
            cli.assert_not_called()  # no holdings file
            (folder / "holdings.json").write_text("{}")
            dr.check_top20(None)
            dr.check_top20(date(2026, 12, 16))
            cli.assert_called_once_with("holdings", "top20", "--date", "2026-12-16")
            (folder / "reports").mkdir()
            (folder / "reports" / "2026-12-16-top20.json").write_text("{}")
            dr.check_top20(date(2026, 12, 16))
            self.assertEqual(cli.call_count, 1)

    def test_a_failed_check_is_left_for_the_notification(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "holdings.json").write_text("{}")
        with mock.patch.object(dr, "HOLDINGS", folder), mock.patch.object(dr, "cli", return_value=False) as cli:
            dr.check_holdings(date(2026, 12, 14))
            self.assertEqual((folder / "reports" / "check-failed").read_text(), "2026-12-14")
            cli.return_value = True
            dr.check_holdings(date(2026, 12, 14))
            self.assertFalse((folder / "reports" / "check-failed").exists())

    def test_the_preopen_check_runs_once_before_the_open_of_a_session(self):
        from datetime import datetime, time
        from stockpilot.market import JAPAN
        folder = Path(tempfile.mkdtemp())
        (folder / "holdings.json").write_text("{}")
        day = date(2026, 12, 16)
        at = lambda h, m=0: datetime.combine(day, time(h, m), JAPAN.timezone)
        with mock.patch.object(dr, "HOLDINGS", folder), mock.patch.object(dr, "cli") as cli:
            dr.check_preopen(at(7), [date(2026, 12, 15)])      # not a session day
            dr.check_preopen(at(6, 59), [day])                 # before the morning run
            dr.check_preopen(at(9), [day])                     # the open has passed
            cli.assert_not_called()
            dr.check_preopen(at(7), [day])
            cli.assert_called_once_with("holdings", "preopen", "--date", "2026-12-16")
            (folder / "reports").mkdir()
            (folder / "reports" / "2026-12-16-preopen.json").write_text("{}")
            dr.check_preopen(at(8, 30), [day])
            self.assertEqual(cli.call_count, 1)

    def test_the_disclosure_check_runs_every_weekday_morning_and_never_fails_silently(self):
        from datetime import datetime, time
        from stockpilot.market import JAPAN
        folder = Path(tempfile.mkdtemp())
        (folder / "reports").mkdir()
        at = lambda d, h, m=0: datetime.combine(date(2026, 12, d), time(h, m), JAPAN.timezone)
        saved = folder / "reports" / "2026-12-21-disclosures.json"
        with mock.patch.object(dr, "HOLDINGS", folder), mock.patch.object(dr, "cli", return_value=True) as cli:
            dr.check_disclosures(at(21, 7))  # no watchlist
            (folder / "watchlist.json").write_text('{"rules": {}, "entries": []}')
            for when in (at(19, 7), at(21, 6, 59), at(21, 9)):  # Saturday, too early, after the open
                dr.check_disclosures(when)
            cli.assert_not_called()
            dr.check_disclosures(at(21, 7))
            dr.check_disclosures(at(21, 8, 40))
            self.assertEqual(cli.call_args_list, [mock.call("holdings", "disclosures")] * 2)
            self.assertFalse(saved.exists())
            cli.return_value = False  # stopped without writing anything
            dr.check_disclosures(at(21, 8, 40))
            self.assertEqual(json.loads(saved.read_text())["status"], "failed")

    def test_the_disclosure_check_comes_before_anything_that_stops_the_run(self):
        with mock.patch.object(dr, "check_disclosures") as check, mock.patch.dict("os.environ", {"JQUANTS_API_KEY": ""}):
            self.assertEqual(dr.record(), 1)
        check.assert_called_once()
