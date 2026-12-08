"""Second review of the forward ledger (13f5880): originals in git, sealing, modes, legacy days, scoring."""

from datetime import date, datetime, timedelta
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from stockpilot import agent_run, forward, provenance, swing_ledger
from stockpilot.market import JAPAN

from test_forward import CONFIG, Clock, FakeSource, ai_for, context_for, news_for

D1, D2, END = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 12)


def at(day, hour, minute=0, second=0):
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=JAPAN.timezone)


class Ledger(unittest.TestCase):
    """A ledger root inside a throwaway git repository, built by the real prepare and commit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.root = self.repo / "forward"
        self.root.mkdir()
        (self.root / "config.json").write_text(json.dumps(CONFIG))
        self.source = FakeSource()
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")

    def git(self, *args, when=None):
        env = dict(os.environ, **({"GIT_COMMITTER_DATE": when.isoformat(), "GIT_AUTHOR_DATE": when.isoformat()}
                                  if when else {}))
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, env=env)

    def record(self, when):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "day", when=when)

    def folder(self, day):
        return self.root / "ledger" / str(day)

    def prepare(self, day, news=True, ai=True):
        prepared = forward.prepare(self.source, CONFIG, {}, day, at(day, 17, 30))
        forward.write(self.folder(day) / "input.json", prepared)
        forward.write(self.folder(day) / "context.json", context_for(prepared, at(day, 17, 31)))
        if news:
            forward.write(self.folder(day) / "news.json", news_for(day, at(day, 17, 40)))
        if ai:
            forward.write(self.folder(day) / "ai.json", ai_for(prepared))
        return prepared

    def decide(self, day, ai_missing=False, hour=17, minute=45):
        return forward.commit_day(self.source, self.root, day, lambda: at(day, hour, minute), ai_missing)


class OriginalTests(Ledger):
    def test_changed_target_shares_are_found_even_with_a_matching_seal(self):  # review 1
        self.prepare(D1)
        self.decide(D1)
        self.record(at(D1, 17, 50))
        before = forward.score(self.source, self.root, END, require_git=True)
        self.assertEqual(before["proof"], {str(D1): "proven"})
        path = self.folder(D1) / "decision.json"
        decision = json.loads(path.read_text())
        plan = decision["strategies"]["buy_and_hold"]
        code = next(iter(plan["target_shares"]))
        plan["target_shares"][code], plan["actions"][code] = "0", "cash_wait"  # consistent: only the seal and
        path.write_text(json.dumps(decision))                                  # the original can tell
        with self.assertRaisesRegex(ValueError, f"{D1}: seal.json"):
            forward.score(self.source, self.root, END)
        (self.folder(D1) / "seal.json").write_text(json.dumps(dict(  # a forger also rewrites the seal
            date=str(D1), sealed_at=at(D1, 17, 46).isoformat(), files=forward.file_digests(self.folder(D1)))))
        with self.assertRaisesRegex(ValueError, f"{D1}: decision.json が原本（records:"):
            forward.score(self.source, self.root, END)

    def test_a_deleted_tracked_file_is_an_error(self):  # review 3
        self.prepare(D1)
        self.decide(D1)
        self.record(at(D1, 17, 50))
        (self.folder(D1) / "news.json").unlink()
        with self.assertRaisesRegex(ValueError, f"{D1}: news.json"):
            forward.score(self.source, self.root, END)

    def test_a_decision_recorded_after_the_open_trades_but_is_not_scored(self):  # review 2
        self.prepare(D1)
        self.decide(D1)
        self.record(at(D2, 9, 5))  # collected by the next morning's run
        card = forward.score(self.source, self.root, END, require_git=True)
        self.assertEqual(card["unproven"][0]["proof"], "recorded_after_open")
        self.assertEqual((card["scored_days"], card["outcomes"]), (0, []))
        self.assertEqual(card["portfolio"]["unproven_days"], [str(D1)])
        self.assertEqual(len(card["portfolio"]["strategies"]["buy_and_hold"]["trades"]), 1)

    def test_a_ledger_outside_git_is_refused_when_git_is_required(self):
        with tempfile.TemporaryDirectory() as other:
            root = Path(other)
            (root / "config.json").write_text(json.dumps(CONFIG))
            prepared = forward.prepare(self.source, CONFIG, {}, D1, at(D1, 17, 30))
            forward.write(root / "ledger" / str(D1) / "input.json", prepared)
            forward.write(root / "ledger" / str(D1) / "context.json", context_for(prepared, at(D1, 17, 31)))
            forward.commit_day(self.source, root, D1, lambda: at(D1, 21), ai_missing=True)
            with self.assertRaisesRegex(ValueError, "git の記録がない"):
                forward.score(self.source, root, END, require_git=True)
            self.assertEqual(forward.score(self.source, root, END)["proof"], {str(D1): "no_git"})

    def test_legacy_originals_point_at_the_code_repository(self):
        self.assertEqual(provenance.LEGACY_ORIGINS[("forward-ledger-v1", "2026-12-01")], ("938d33a", "docs/forward"))
        self.assertEqual({d for v, d in forward.LEGACY_DAYS if v == "forward-ledger-v2"},
                         {"2026-12-04", "2026-12-07", "2026-12-08"})


class SealTests(Ledger):
    def test_the_seal_write_crossing_the_open_undoes_the_day(self):  # review 2
        self.prepare(D1)
        clock = Clock([at(D2, 8, 55), at(D2, 8, 59), at(D2, 8, 59, 30), at(D2, 8, 59, 40), at(D2, 9, 0, 1)])
        with self.assertRaisesRegex(ValueError, "seal.json の保存が翌営業日"):
            forward.commit_day(self.source, self.root, D1, clock)
        self.assertFalse((self.folder(D1) / "decision.json").exists())
        self.assertFalse((self.folder(D1) / "seal.json").exists())

    def test_a_run_killed_before_the_seal_leaves_an_unconfirmed_day(self):  # review 2
        self.prepare(D1)
        with mock.patch.object(forward, "seal", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.decide(D1)
        self.assertFalse((self.folder(D1) / "decision.json").exists())  # rolled back when the process survives
        report = forward.commit(self.source, self.root, D1, at(D1, 17, 45))
        forward.write(self.folder(D1) / "decision.json", report, exclusive=True)  # as if killed right here
        self.prepare(D2)
        with self.assertRaisesRegex(ValueError, "確定済みの判断がありません"):
            forward.score(self.source, self.root, END)
        status = forward.check_day(self.root, D1, D2)
        self.assertEqual(status["status"], "unconfirmed")
        self.assertIn("seal.json がない", status["reason"])
        self.assertTrue(forward.seal_pending(self.root, D1, lambda: at(D1, 18), D2))  # the next run, before 9:00
        self.assertEqual(forward.check_day(self.root, D1, D2)["status"], "confirmed")

    def test_year_end_and_exactly_nine(self):  # review 5
        class Holidays(FakeSource):
            def calendar(self, start, end):
                off = {date(2024, 12, 31), date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3)}
                return {d: trading and d not in off for d, trading in super().calendar(start, end).items()}
        self.source = Holidays()
        day = date(2024, 12, 30)
        self.prepare(day, news=False, ai=False)
        with self.assertRaisesRegex(ValueError, "2025-01-06 の寄付き後"):
            forward.commit_day(self.source, self.root, day, lambda: at(date(2025, 1, 6), 9), ai_missing=True)
        report = forward.commit_day(self.source, self.root, day, lambda: at(date(2025, 1, 6), 8, 59, 59), True)
        self.assertEqual(report["execution_date"], "2025-01-06")
        self.assertEqual(forward.check_day(self.root, day, date(2025, 1, 6))["status"], "confirmed")
        with self.assertRaisesRegex(ValueError, "翌営業日 2024-12-31 と違います"):
            forward.check_day(self.root, day, date(2024, 12, 31))


class RuleTests(Ledger):
    def test_new_days_need_context_and_the_config_hash(self):  # review 5
        prepared = self.prepare(D1)
        (self.folder(D1) / "context.json").unlink()
        with self.assertRaisesRegex(ValueError, "context.json がありません"):
            self.decide(D1)
        forward.write(self.folder(D1) / "context.json", context_for(prepared, at(D1, 17, 31)))
        decision = self.decide(D1)
        del decision["config_sha256"]
        for name in ("decision.json", "seal.json"):
            (self.folder(D1) / name).unlink()
        forward.write(self.folder(D1) / "decision.json", decision)
        forward.write(self.folder(D1) / "seal.json", dict(date=str(D1), sealed_at=at(D1, 17, 46).isoformat(),
                                                         files=forward.file_digests(self.folder(D1))))
        with self.assertRaisesRegex(ValueError, "config_sha256"):
            forward.check_day(self.root, D1, D2)

    def test_an_ai_missing_day_must_be_fixed_without_news_or_ai_from_21(self):  # review 4, 5
        prepared = self.prepare(D1, news=False, ai=False)
        decision = self.decide(D1, ai_missing=True, hour=21)
        self.assertEqual(decision["mode"], "ai_missing")
        for name in ("decision.json", "seal.json"):
            (self.folder(D1) / name).unlink()
        decision["committed_at"] = at(D1, 20, 59).isoformat()  # fixed too early
        forward.write(self.folder(D1) / "decision.json", decision)
        forward.write(self.folder(D1) / "seal.json", dict(date=str(D1), sealed_at=at(D1, 21).isoformat(),
                                                         files=forward.file_digests(self.folder(D1))))
        with self.assertRaisesRegex(ValueError, "AI判断なしの確定が 21:00 より前"):
            forward.check_day(self.root, D1, D2)
        self.assertTrue(prepared)

    def test_a_half_written_ai_file_of_an_open_day_does_not_stop_scoring(self):  # review 3
        self.prepare(D1)
        self.decide(D1)
        self.prepare(D2, ai=False)
        (self.folder(D2) / "ai.json").write_text('{"input_sha')
        card = forward.score(self.source, self.root, END)
        self.assertEqual((card["decision_days"], [u["date"] for u in card["unconfirmed"]]), (1, [str(D2)]))
        (self.folder(D1) / "ai.json").write_text('{"input_sha')  # a confirmed day's file: named error
        with self.assertRaisesRegex(ValueError, f"{D1}: ai.json を読めません"):
            forward.score(self.source, self.root, END)

    def test_a_broken_input_is_found_on_its_own(self):  # review 3
        (self.folder(D1)).mkdir(parents=True)
        (self.folder(D1) / "input.json").write_text("{")
        with self.assertRaisesRegex(ValueError, f"{D1}: input.json を読めません"):
            forward.check_prepared(self.root, D1)

    def test_a_missing_day_between_decisions_is_listed(self):  # review 6
        self.prepare(D1, news=False, ai=False)
        forward.commit_day(self.source, self.root, D1, lambda: at(D1, 21), ai_missing=True)
        self.record(at(D1, 21, 30))  # inside git, only days recorded before the open are scored
        day3 = date(2024, 6, 5)
        self.prepare(day3, news=False, ai=False)
        forward.commit_day(self.source, self.root, day3, lambda: at(day3, 21), ai_missing=True)
        self.record(at(day3, 21, 30))
        card = forward.score(self.source, self.root, END)
        self.assertEqual(card["unconfirmed"], [dict(date=str(D2), reason="判断日のフォルダがない（入力を作れなかった）")])
        self.assertEqual(card["summary"]["5"]["pending"], {})
        self.assertEqual(forward.score(self.source, self.root, date(2024, 6, 7))["summary"]["5"]["pending"],
                         {"not_matured": 2})

    def test_scores_name_the_market_data_they_used(self):  # review 7
        self.prepare(D1, news=False, ai=False)
        forward.commit_day(self.source, self.root, D1, lambda: at(D1, 21), ai_missing=True)
        snapshot = {}
        card = forward.score(self.source, self.root, END, now=at(END, 18), snapshot=snapshot)
        basis = card["data_basis"]
        self.assertEqual(basis["fetched_at"], at(END, 18).isoformat())
        self.assertEqual(set(basis["prices"]), {"x0000", "mkt00"})
        self.assertEqual(snapshot["sessions"][0], str(D1))
        again = forward.score(self.source, self.root, END, now=at(END, 18))
        self.assertEqual(again["data_basis"], basis)


class SharingTests(Ledger):
    def setUp(self):
        super().setUp()
        for root in ("docs/forward", "docs/forward-v2"):
            (self.repo / root).mkdir(parents=True)
            (self.repo / root / "config.json").write_text(json.dumps(CONFIG))

    def day(self, root):
        return self.repo / root / "ledger" / str(D1)

    def prepared(self, root, news=False, ai=False):
        self.root = self.repo / root
        return self.prepare(D1, news=news, ai=ai)

    def runner(self, when):
        def run(args, **kwargs):
            root = self.repo / args[args.index("--root") + 1]
            try:
                forward.commit_day(self.source, root, D1, lambda: when, "--ai-missing" in args)
                return subprocess.CompletedProcess(args, 0, "", "")
            except ValueError as err:
                return subprocess.CompletedProcess(args, 1, "", str(err))
        return run

    def test_v2_follows_an_ai_missing_v1_and_moves_its_leftover_views(self):  # review 4
        self.prepared("docs/forward")
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 21), ai_missing=True)
        self.prepared("docs/forward-v2", ai=True)  # a valid ai.json left by an earlier attempt
        ok, _ = agent_run.share_judgment(self.repo, D1, "docs/forward", "docs/forward-v2", lambda m: None,
                                         runner=self.runner(at(D1, 21, 1)))
        v2 = json.loads((self.day("docs/forward-v2") / "decision.json").read_text())
        self.assertEqual((ok, v2["ai_missing"], v2["news_sha256"]), (False, True, None))
        self.assertTrue((self.repo / f"data/agent-rejected/{D1}-docs-forward-v2/ai.json").exists())

    def test_v2_takes_the_views_of_v1_not_its_own_leftovers(self):  # review 4
        prepared = self.prepared("docs/forward", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 17, 45))
        self.prepared("docs/forward-v2")
        forward.write(self.day("docs/forward-v2") / "ai.json", ai_for(prepared, view="avoid"))
        ok, files = agent_run.share_judgment(self.repo, D1, "docs/forward", "docs/forward-v2", lambda m: None,
                                             runner=self.runner(at(D1, 17, 50)))
        v1 = json.loads((self.day("docs/forward") / "decision.json").read_text())
        v2 = json.loads((self.day("docs/forward-v2") / "decision.json").read_text())
        self.assertTrue(ok)
        self.assertEqual((v2["ai_sha256"], v2["news_sha256"]), (v1["ai_sha256"], v1["news_sha256"]))

    def test_views_changed_after_the_v1_seal_are_not_shared(self):  # 2nd review 2
        prepared = self.prepared("docs/forward", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 17, 45))
        forward.write(self.day("docs/forward") / "ai.json", ai_for(prepared, view="avoid"))  # after the seal
        self.prepared("docs/forward-v2")
        ok, files = agent_run.share_judgment(self.repo, D1, "docs/forward", "docs/forward-v2", lambda m: None,
                                             runner=self.runner(at(D1, 17, 50)))
        self.assertEqual((ok, files), (False, []))
        self.assertFalse((self.day("docs/forward-v2") / "decision.json").exists())
        self.assertFalse((self.day("docs/forward-v2") / "ai.json").exists())

    def test_views_left_by_an_earlier_attempt_are_committed_too(self):  # 2nd review 2
        prepared = self.prepared("docs/forward", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 17, 45))
        self.prepared("docs/forward-v2")
        for name in ("news.json", "ai.json"):  # the same bytes, copied by a run that stopped before the commit
            (self.day("docs/forward-v2") / name).write_bytes((self.day("docs/forward") / name).read_bytes())
        ok, files = agent_run.share_judgment(self.repo, D1, "docs/forward", "docs/forward-v2", lambda m: None,
                                             runner=self.runner(at(D1, 17, 50)))
        self.assertEqual((ok, [p.name for p in files]), (True, ["news.json", "ai.json", "decision.json", "seal.json"]))
        self.assertTrue(prepared)

    def test_a_missing_cli_at_21_still_falls_back(self):  # review 4
        self.prepared("docs/forward")
        with mock.patch.object(agent_run, "claude_binary", return_value=None):
            ok, files = agent_run.agent_judgment(self.repo, D1, "k", lambda m: None, runner=self.runner(at(D1, 21)),
                                                 source=self.source, clock=lambda: at(D1, 21))
        self.assertEqual((ok, [p.name for p in files]), (False, ["decision.json", "seal.json"]))

    def test_a_data_source_failure_keeps_checked_views(self):  # review 4
        self.prepared("docs/forward", news=True, ai=True)
        failing = lambda args, **kw: subprocess.CompletedProcess(args, forward.TEMPORARY_FAILURE, "", "HTTP 503")
        with mock.patch.dict("os.environ", {"STOCKPILOT_CLAUDE_BIN": "/bin/claude"}):
            ok, files = agent_run.agent_judgment(self.repo, D1, "k", lambda m: None, runner=failing,
                                                 source=self.source, clock=lambda: at(D1, 21))
        self.assertEqual((ok, files), (False, []))
        self.assertTrue((self.day("docs/forward") / "ai.json").exists())


class RankTests(unittest.TestCase):
    def test_common_days_and_both_denominators(self):  # review 6
        rows = []
        for d, ai, q in (("d1", [1, 2, 3], [1, 2, 3]), ("d2", [1, 1, 1], [3, 2, 1])):
            for c in range(3):
                rows.append(dict(date=d, code=str(c), horizon=5, actual_pct=c, excess_pct=0, total_pct=None,
                                 excess_total_pct=[1, 2, 3][c], quant_pct=q[c], ai_pct=ai[c], ai_status="forecast",
                                 ai_view="watch"))
        five = forward.summarize(rows)["5"]
        self.assertEqual(five["rank_ic_ai"]["positive_share_of_computable"], [1, 1])
        self.assertEqual(five["rank_ic_ai"]["positive_share_of_all_days"], [1, 2])
        self.assertEqual(five["rank_ic_ai"]["not_computable"], ["d2"])
        self.assertEqual(five["rank_ic_common"], dict(days=1, mean_ai=1.0, mean_quant=1.0, positive_ai=1,
                                                      positive_quant=1, ai_higher_days=0))


class SwingFileTests(unittest.TestCase):
    def test_an_empty_swing_file_is_not_whole(self):  # review 8
        with tempfile.TemporaryDirectory() as t:
            path = Path(t, "2024-06-03.json")
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "項目がありません"):
                swing_ledger.check_saved(path, t)
            whole = dict(ledger_version=swing_ledger.LEDGER_VERSION, rule_versions={}, date="2024-06-03",
                         recorded_at="", late=False, bars_sha256="", topix_above_sma200=True, eligible=0, signals={})
            path.write_text(json.dumps(whole))  # every field, but no setup lists (3rd review 7)
            with self.assertRaisesRegex(ValueError, "signals が型"):
                swing_ledger.check_saved(path, t)


class SecondReviewTests(Ledger):
    """Review of 36fc632: what ``proven`` needs, deleted files, legacy roots, broken decisions, denominators."""

    def test_proven_needs_every_file_of_the_day_in_git_before_the_open(self):  # 2nd review 1
        self.prepare(D1)
        self.decide(D1)
        self.git("add", f"forward/ledger/{D1}/decision.json")
        self.git("commit", "-q", "-m", "decision only", when=at(D1, 17, 50))
        state = forward.check_day(self.root, D1, D2, require_git=True)
        self.assertEqual(state["proof"], "unrecorded")
        self.assertEqual(state["unrecorded_files"], ["input.json", "context.json", "news.json", "ai.json", "seal.json"])
        self.record(at(D2, 9, 5))
        self.assertEqual(forward.check_day(self.root, D1, D2, require_git=True)["proof"], "recorded_after_open")
        card = forward.score(self.source, self.root, END, require_git=True)
        self.assertEqual((card["scored_days"], card["portfolio"]["comparison"]), (0, "reference"))  # 2nd review 4
        self.assertIn("コミッター時刻", card["proof_basis"])

    def test_a_fully_recorded_day_is_proven_and_formal(self):
        self.prepare(D1)
        self.decide(D1)
        self.record(at(D1, 17, 50))
        card = forward.score(self.source, self.root, END, require_git=True)
        self.assertEqual((card["proof"], card["portfolio"]["comparison"]), ({str(D1): "proven"}, "formal"))

    def test_a_deleted_seal_or_decision_is_an_error_not_an_unconfirmed_day(self):  # 2nd review 3
        self.prepare(D1)
        self.decide(D1)
        self.record(at(D1, 17, 50))
        for name in ("seal.json", "decision.json"):
            (self.folder(D1) / name).unlink()
            with self.assertRaisesRegex(ValueError, f"{D1}: (seal|decision).json が作業ツリーにありません"):
                forward.check_day(self.root, D1, D2, require_git=True)
            with self.assertRaisesRegex(ValueError, "作業ツリーにありません"):
                forward.score(self.source, self.root, END)

    def test_a_decision_without_strategies_is_not_sealed(self):  # 2nd review 5
        self.prepare(D1)
        report = forward.commit(self.source, self.root, D1, at(D1, 17, 45))
        del report["strategies"]
        forward.write(self.folder(D1) / "decision.json", report, exclusive=True)  # a stopped, broken write
        with self.assertRaisesRegex(ValueError, "decision.json に項目がありません: \\['strategies'\\]"):
            forward.seal_pending(self.root, D1, lambda: at(D1, 18), D2)
        self.assertFalse((self.folder(D1) / "seal.json").exists())

    def test_negative_or_unparsable_shares_are_refused(self):  # 2nd review 5
        decision = forward.commit(self.source, self.prepare_only(D1), D1, at(D1, 17, 45))
        for bad in ("-1", "abc", "NaN"):
            plan = decision["strategies"]["buy_and_hold"]  # holds every issue from the first day
            plan["target_shares"] = {c: bad for c in plan["positions_before"]}
            with self.assertRaisesRegex(ValueError, "株数が不正"):
                forward.check_decision(D1, decision, legacy=False)

    def prepare_only(self, day):
        self.prepare(day)
        return self.root

    def test_a_day_whose_version_differs_from_its_root_is_an_error(self):  # 2nd review 6
        self.prepare(D1)
        self.decide(D1)
        (self.root / "config.json").write_text(json.dumps(dict(CONFIG, ledger_version="forward-ledger-v2")))
        with self.assertRaisesRegex(ValueError, "この台帳の版 forward-ledger-v2 と違います"):
            forward.check_day(self.root, D1, D2)

    def test_a_missing_legacy_original_is_named(self):  # 2nd review 6 (shallow clone)
        self.prepare(D1)
        self.record(at(D1, 17, 50))
        with mock.patch.object(provenance, "CODE_REPO", self.repo):  # a repository without 938d33a
            with self.assertRaisesRegex(ValueError, "原本不足"):
                provenance.day_originals(self.folder(D1), "forward-ledger-v1", "2026-12-01")

    def test_quotes_are_saved_as_fields(self):  # 2nd review 8
        from stockpilot.history import Quote
        from decimal import Decimal
        self.assertEqual(forward.plain({D1: Quote(Decimal("1.5"), None, None, Decimal("2"), Decimal("1"))}),
                         {str(D1): dict(open="1.5", high=None, low=None, close="2", factor="1")})


class DenominatorTests(unittest.TestCase):
    def test_a_day_where_the_ai_abstained_on_every_issue_counts_in_all_days(self):  # 2nd review 7
        rows = []
        for d, ai in (("d1", [1, 2, 3]), ("d2", [None, None, None])):
            for c in range(3):
                rows.append(dict(date=d, code=str(c), horizon=5, actual_pct=c, excess_pct=0, total_pct=None,
                                 excess_total_pct=[1, 2, 3][c], quant_pct=[1, 2, 3][c], ai_pct=ai[c],
                                 ai_status="forecast" if ai[c] is not None else "abstained", ai_view="watch"))
        ic = forward.summarize(rows)["5"]["rank_ic_ai"]
        self.assertEqual((ic["positive_share_of_computable"], ic["positive_share_of_all_days"]), ([1, 1], [1, 2]))
        self.assertEqual(ic["no_forecast_days"], ["d2"])


class ThirdReviewTests(Ledger):
    """Review of 9f59b1e: lost folders, rebuilt decisions, formal comparisons, shared next sessions, denominators."""

    def test_a_recorded_day_folder_that_is_gone_stops_the_scoring(self):  # 3rd review 1
        for day in (D1, D2):
            self.prepare(day)
            self.decide(day)
            self.record(at(day, 17, 50))
        shutil.rmtree(self.folder(D2))
        with self.assertRaisesRegex(ValueError, f"{D2}: .* が作業ツリーにありません"):
            forward.score(self.source, self.root, END, require_git=True)

    def test_an_unsealed_decision_must_match_its_rebuild(self):  # 3rd review 2
        self.prepare(D1)
        report = forward.commit(self.source, self.root, D1, at(D1, 17, 45))
        plan = report["strategies"]["buy_and_hold"]
        code = next(iter(plan["target_shares"]))
        plan["target_shares"][code], plan["actions"][code] = "0", "cash_wait"  # well-formed and consistent
        forward.write(self.folder(D1) / "decision.json", report, exclusive=True)
        with self.assertRaisesRegex(ValueError, "再計算と一致しません: \\['strategies'\\]"):
            forward.seal_pending(self.root, D1, lambda: at(D1, 18), D2, self.source)
        self.assertFalse((self.folder(D1) / "seal.json").exists())

    def test_an_untouched_unsealed_decision_is_sealed(self):
        self.prepare(D1)
        report = forward.commit(self.source, self.root, D1, at(D1, 17, 45))
        forward.write(self.folder(D1) / "decision.json", report, exclusive=True)
        self.assertTrue(forward.seal_pending(self.root, D1, lambda: at(D1, 18), D2, self.source))

    def test_actions_issues_and_units_must_follow_the_input(self):  # 3rd review 2
        self.prepare(D1)
        config = dict(CONFIG, universe={"x0000": {"peer": "peer0", "lot": 7}})  # buy_and_hold's 168 is 24 lots
        cases = [("actions", "0", "buy", "0", "売買 buy が保有と目標"),
                 ("issue", "0", "buy", "7", "対象外の銘柄")]
        for label, before, action, target, message in cases:
            decision = forward.commit(self.source, self.root, D1, at(D1, 17, 45))
            plan = decision["strategies"]["quantitative"]
            code = "zz999" if label == "issue" else "x0000"
            plan["positions_before"], plan["target_shares"], plan["actions"] = {code: before}, {code: target}, {code: action}
            with self.assertRaisesRegex(ValueError, message):
                forward.check_decision(D1, decision, False, config)
        # 4th review 2: 50 shares of a 7-share lot kept after a corporate action is a valid decision
        decision = forward.commit(self.source, self.root, D1, at(D1, 17, 45))
        plan = decision["strategies"]["quantitative"]
        plan["positions_before"], plan["target_shares"], plan["actions"] = {"x0000": "50"}, {"x0000": "50"}, {"x0000": "hold"}
        forward.check_decision(D1, decision, False, config)

    def test_comparison_is_formal_only_with_every_proof_and_metric(self):  # 3rd review 3
        with tempfile.TemporaryDirectory() as other:
            root = Path(other)
            (root / "config.json").write_text(json.dumps(CONFIG))
            prepared = forward.prepare(self.source, CONFIG, {}, D1, at(D1, 17, 30))
            forward.write(root / "ledger" / str(D1) / "input.json", prepared)
            forward.write(root / "ledger" / str(D1) / "context.json", context_for(prepared, at(D1, 17, 31)))
            forward.commit_day(self.source, root, D1, lambda: at(D1, 21), ai_missing=True)
            portfolio = forward.score(self.source, root, END)["portfolio"]
            self.assertEqual(portfolio["comparison"], "reference")
            self.assertIn("git の記録で確かめていない日", portfolio["comparison_reasons"][0])
        reasons = forward.comparison_reasons({}, [], [], {"buy_and_hold": dict(cumulative_return_pct=None,
                                                                                max_drawdown_pct=None, missing="欠損")})
        self.assertEqual(reasons, ["buy_and_hold の cumulative_return_pct, max_drawdown_pct が出せない（欠損）"])

    def test_root_without_config_is_refused(self):  # 3rd review 7
        self.prepare(D1)
        self.decide(D1)
        (self.root / "config.json").unlink()
        with self.assertRaisesRegex(ValueError, "config.json がありません"):
            forward.check_day(self.root, D1, D2)


class ThirdReviewSharingTests(SharingTests):
    def test_v1_with_another_next_session_is_not_shared(self):  # 3rd review 4
        self.prepared("docs/forward", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 17, 45))
        self.prepared("docs/forward-v2")
        ok, files = agent_run.share_judgment(self.repo, D1, "docs/forward", "docs/forward-v2", lambda m: None,
                                             runner=self.runner(at(D1, 17, 50)), next_session=date(2024, 6, 5))
        self.assertEqual((ok, files), (False, []))
        self.assertFalse((self.day("docs/forward-v2") / "decision.json").exists())

    def test_a_shared_day_with_another_next_session_is_named(self):  # 3rd review 4 (recovery)
        self.prepared("docs/forward", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 17, 45))
        self.prepared("docs/forward-v2")
        agent_run.share_judgment(self.repo, D1, "docs/forward", "docs/forward-v2", lambda m: None,
                                 runner=self.runner(at(D1, 17, 50)))
        shared = lambda: forward.shared_state(self.repo / "docs/forward", self.repo / "docs/forward-v2", D1)
        self.assertEqual(shared(), ("match", []))
        path = self.day("docs/forward-v2") / "decision.json"
        decision = json.loads(path.read_text())
        decision["execution_date"] = "2024-06-05"
        path.write_text(json.dumps(decision))
        self.assertEqual(shared()[0], "source_invalid")  # v1 is checked for v2's next session first


class MaturedDayTests(unittest.TestCase):
    def test_days_without_prices_stay_in_the_denominator(self):  # 3rd review 5
        rows = [dict(date="d1", code=str(c), horizon=5, actual_pct=c, excess_pct=0, total_pct=None,
                     excess_total_pct=[1, 2, 3][c], quant_pct=[1, 2, 3][c], ai_pct=[1, 2, 3][c],
                     ai_status="forecast", ai_view="watch") for c in range(3)]
        five = forward.summarize(rows, {5: {"actual_missing": 3}}, {5: ["d1", "d2", "d3"]}, {5: {"d2"}})["5"]
        ic = five["rank_ic_ai"]
        self.assertEqual((ic["positive_share_of_all_days"], ic["no_outcome_days"], ic["no_forecast_days"]),
                         ([1, 3], ["d2"], ["d3"]))


class Gapped(FakeSource):
    """Prices with holes: ``gaps`` drops a code's bar on a day, ``no_open`` keeps the bar without its open."""

    def __init__(self, gaps=(), no_open=()):
        super().__init__()
        self.gaps, self.no_open = set(gaps), set(no_open)

    def records(self, path, params):
        for row in super().records(path, params):
            key = (row["Code"], date.fromisoformat(row["Date"]))
            if key in self.gaps:
                continue
            yield dict(row, O=None) if key in self.no_open else row


class FourthReviewTests(Ledger):
    """Review of e9ed71d: number formats, missing prices, lapsed orders, shared roots."""

    def decided(self, day, source=None):
        self.source = source or self.source
        self.prepare(day, news=False, ai=False)
        forward.commit_day(self.source, self.root, day, lambda: at(day, 21), ai_missing=True)
        self.record(at(day, 21, 30))  # proven, so the day is scored

    def test_a_rebuild_that_differs_only_in_number_format_is_accepted(self):  # 4th review 4
        self.prepare(D1)
        report = forward.stable(forward.commit(self.source, self.root, D1, at(D1, 17, 45)))
        plan = report["strategies"]["buy_and_hold"]
        plan["cash_before_yen"] += "0" if "." in plan["cash_before_yen"] else ".0"
        forward.write(self.folder(D1) / "decision.json", report, exclusive=True)
        self.assertTrue(forward.seal_pending(self.root, D1, lambda: at(D1, 18), D2, self.source))
        self.assertTrue(forward.same({"a": "1.50", "b": ["x0000"]}, {"a": "1.5", "b": ["x0000"]}))
        self.assertFalse(forward.same({"a": "1.5"}, {"a": "1.6"}))

    def test_one_missing_price_on_the_last_session_keeps_the_calendar(self):  # 4th review 5
        end = date(2024, 6, 10)  # D1 + 5 sessions
        self.decided(D1, Gapped(gaps={("x0000", end)}))
        with mock.patch.object(forward, "AUTOMATED_FROM", D1):
            card = forward.score(self.source, self.root, end)
        self.assertEqual(card["scored_through"], str(end))
        five = card["summary"]["5"]
        self.assertEqual(five["pending"], {"actual_missing": 1})
        self.assertEqual(five["rank_ic_ai"]["positive_share_of_all_days"], [0, 1])
        self.assertEqual(card["summary_automated"]["5"]["matured_days"], 1)  # the automated summary keeps it too
        self.assertEqual(card["portfolio"]["comparison"], "reference")  # its close is missing for the portfolio

    def test_a_day_with_some_outcomes_missing_is_never_positive(self):  # 4th review 5
        ic = forward.rank_ic([dict(date="d1", ai_pct=a, quant_pct=a, excess_total_pct=x)
                              for a, x in ((1, 1), (2, 2), (3, 3), (4, None))], "ai_pct", compare="quant_pct")
        self.assertEqual((ic["positive_share_of_all_days"], ic["no_outcome_days"]), ([0, 1], ["d1"]))

    def test_an_order_lapsed_for_a_missing_open_is_named(self):  # 4th review 6
        self.decided(D1, Gapped(no_open={("x0000", D2)}))
        portfolio = forward.score(self.source, self.root, END)["portfolio"]
        self.assertEqual(portfolio["comparison"], "reference")
        self.assertTrue(any("始値欠損で失効" in r and "x0000" in r for r in portfolio["comparison_reasons"]))


class FourthReviewSharingTests(SharingTests):
    def test_a_v2_day_without_its_v1_day_is_not_a_match(self):  # 4th review 3
        self.prepared("docs/forward-v2", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward-v2", D1, lambda: at(D1, 17, 45))
        state = forward.shared_state(self.repo / "docs/forward", self.repo / "docs/forward-v2", D1)
        self.assertEqual(state, ("no_source", []))
        card = forward.score(self.source, self.repo / "docs/forward-v2", END, source_root=self.repo / "docs/forward")
        self.assertEqual(card["portfolio"]["comparison"], "reference")
        self.assertIn("no_source", card["portfolio"]["comparison_reasons"][-1])

    def test_different_inputs_are_not_a_match(self):
        self.prepared("docs/forward", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward", D1, lambda: at(D1, 17, 45))
        self.prepared("docs/forward-v2", news=True, ai=True)
        forward.commit_day(self.source, self.repo / "docs/forward-v2", D1, lambda: at(D1, 17, 46))
        path = self.day("docs/forward-v2") / "input.json"
        self.assertEqual(forward.shared_state(self.repo / "docs/forward", self.repo / "docs/forward-v2", D1)[0], "match")
        prepared = json.loads(path.read_text())
        prepared["input_sha256"] = "0" * 64
        path.write_text(json.dumps(prepared))
        self.assertEqual(forward.shared_state(self.repo / "docs/forward", self.repo / "docs/forward-v2", D1)[0],
                         "different_input")


if __name__ == "__main__":
    unittest.main()
