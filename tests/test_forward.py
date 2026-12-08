from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from stockpilot import forward
from stockpilot.market import JAPAN

START = date(2021, 1, 4)
LAST = date(2025, 3, 31)


class Clock:
    """Returns the given times in order, then the last one; ``jump`` moves it forward from then on."""

    def __init__(self, times):
        self.times = list(times)

    def __call__(self):
        return self.times.pop(0) if len(self.times) > 1 else self.times[0]

    def jump(self, when):
        self.times = [when]


class FakeSource:
    """Weekday calendar; ``x`` rises faster than the market and its peer."""

    def __init__(self):
        days = [START + timedelta(days=i) for i in range((LAST - START).days + 1)]
        self.sessions = [d for d in days if d.weekday() < 5]
        self.paths = []

    def calendar(self, start, end):
        return {start + timedelta(days=i): (start + timedelta(days=i)).weekday() < 5
                for i in range((end - start).days + 1)}

    def issues(self, day):
        return {code: None for code in ("x0000", "peer0", "mkt00")}

    def disclosures(self, code):
        return []

    def records(self, path, params):
        self.paths.append(path)
        code = params["code"]
        start, end = date.fromisoformat(params["from"]), date.fromisoformat(params["to"])
        growth = {"x0000": D("1.002"), "peer0": D("1.0005"), "mkt00": D("1.0003")}[code]
        for i, day in enumerate(self.sessions):
            if start <= day <= end:
                close = (D(100) * growth ** i).quantize(D("0.1"))
                yield dict(Date=str(day), Code=code, AdjFactor=1, O=close, H=close + 1, L=close - 1, C=close)


CONFIG = dict(calibration_years=2, benchmark="mkt00", benchmark_lot=1,
              universe={"x0000": {"peer": "peer0", "lot": 1}}, cash_yen=100000, fee_bps=10,
              max_weight_pct=50, max_loss_pct=12, sizing_horizon=20)


def evening(day):
    """21:00 JST: late enough for the explicit ai_missing fallback, well before the next open."""
    return datetime.combine(day, datetime.min.time(), JAPAN.timezone).replace(hour=21)


FORECAST = {"5": 1.0, "10": 1.5, "20": 2.0, "60": 3.0, "120": 4.0}


def news_for(day, at=None):
    at = (at or evening(day)).isoformat()
    return dict(date=str(day), author="test", searches=[dict(query="x0000 ニュース", fetched_at=at)], items=[])


def context_for(prepared, at=None, events=()):
    return dict(date=prepared["date"], prepared_at=(at or evening(date.fromisoformat(prepared["date"]))).isoformat(),
                input_sha256=prepared["input_sha256"], calendar={"events": list(events)})


def ai_for(prepared, forecast=None, view="allow"):
    return dict(input_sha256=prepared["input_sha256"], author="test", issues={"x0000": dict(
        view=view, reason="上昇基調", evidence_ids=["input:relative.market20_pp"],
        forecast_pct=dict(FORECAST if forecast is None else forecast))})


class UniverseDateTests(unittest.TestCase):
    def test_weekend_universe_date_uses_the_previous_session(self):
        """2025-03-04 calibrates from 2023-03-04, a Saturday. J-Quants answers a holiday with the next session's
        list, so the master must be read for Friday 2023-03-03 instead."""
        from stockpilot.history import market_dataset

        source, asked = FakeSource(), []
        source.issues = lambda day: asked.append(day) or {code: None for code in ("x0000", "peer0", "mkt00")}
        config = forward.day_config(CONFIG, {}, date(2025, 3, 4))
        self.assertEqual(config["as_of_universe"], "2023-03-04")
        market_dataset(source, config, date(2025, 3, 4))
        self.assertEqual(asked, [date(2023, 3, 3)])


class SupplySource(FakeSource):
    """Adds margin balances and a short report; the other supply datasets answer like an unpaid plan."""

    def issues(self, day):
        from stockpilot.market import Issue
        self.issue_days = getattr(self, "issue_days", []) + [day]
        return {"x0000": Issue(name="x", in_scope=True, sector="3650", market="0111"), "peer0": None, "mkt00": None}

    def records(self, path, params):
        from stockpilot.market import MarketDataError
        if path == "/markets/margin-interest":
            return iter([dict(Date="2024-05-31", PubDate="2024-06-03", Code="x0000", IssType="2",
                              LongVol="9000", ShrtVol="3000")])
        if path == "/markets/short-sale-report":
            return iter([dict(DiscDate="2024-05-30", CalcDate="2024-05-29", Code="x0000", SSName="A",
                              DICName="-", FundName="-", ShrtPosToSO="0.0123")])
        if path.startswith("/markets/") or path.startswith("/equities/investor"):
            raise MarketDataError(f"J-Quants {path} returned HTTP 403")
        return super().records(path, params)


class SupplyInputTests(unittest.TestCase):
    def test_supply_summary_is_added_when_configured(self):
        source = SupplySource()
        day = date(2024, 6, 3)
        report = forward.prepare(source, dict(CONFIG, supply_demand=True), {}, day, evening(day))
        supply = report["input"]["symbols"]["x0000"]["supply_demand"]
        self.assertEqual(supply["margin"]["long_short_ratio"], 3.0)
        self.assertEqual(supply["short_positions"]["reported_short_pct_of_shares"], 1.23)
        self.assertTrue(any("Standard" in m for m in supply["missing"]))
        self.assertEqual(source.issue_days[-1], day)
        plain = forward.prepare(FakeSource(), CONFIG, {}, day, evening(day))
        self.assertNotIn("supply_demand", plain["input"]["symbols"]["x0000"])


class ForwardLedgerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        (self.root / "config.json").write_text(json.dumps(CONFIG))  # the root names its ledger version
        self.source = FakeSource()

    def tearDown(self):
        self.folder.cleanup()

    def prepare(self, day):
        report = forward.prepare(self.source, CONFIG, {}, day, evening(day))
        forward.write(self.root / "ledger" / str(day) / "input.json", report)
        forward.write(self.root / "ledger" / str(day) / "context.json", context_for(report))
        return report

    def commit(self, day, ai_missing=True):
        return forward.commit_day(self.source, self.root, day, lambda: evening(day), ai_missing)

    def test_calibration_ends_before_decision_day(self):
        report = self.prepare(date(2024, 6, 3))
        self.assertEqual(report["config"]["calibration_end"], "2024-06-02")
        self.assertEqual(report["config"]["calibration_start"], "2022-06-03")
        self.assertEqual(report["input_sha256"], forward.digest(report["input"]))
        with self.assertRaisesRegex(ValueError, "17時"):
            forward.prepare(self.source, CONFIG, {}, date(2024, 6, 3), evening(date(2024, 6, 3)).replace(hour=16))

    def test_ai_needs_evidence_that_exists_in_the_input(self):
        report = self.prepare(date(2024, 6, 3))
        ai = dict(input_sha256=report["input_sha256"], author="test", issues={
            "x0000": dict(view="allow", reason="上昇基調", evidence_ids=["input:metrics.momentum20_pct"],
                          forecast_pct=dict(FORECAST))})
        forward.validate_ai(report, ai)
        ai["issues"]["x0000"]["evidence_ids"] = ["input:metrics.not_a_field"]
        with self.assertRaisesRegex(ValueError, "根拠ID"):
            forward.validate_ai(report, ai)
        ai["issues"]["x0000"]["evidence_ids"] = []
        with self.assertRaisesRegex(ValueError, "根拠ID"):
            forward.validate_ai(report, ai)
        ai["input_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "input_sha256"):
            forward.validate_ai(report, ai)

    def test_daily_cycle_rebuilds_positions_and_scores_matured_forecasts(self):
        first, second = date(2024, 6, 3), date(2024, 6, 4)
        self.prepare(first)
        report = self.commit(first)
        self.assertTrue(report["ai_missing"])
        self.assertEqual(report["execution_date"], "2024-06-04")
        self.assertEqual(report["strategies"]["buy_and_hold"]["actions"], {"x0000": "buy"})
        self.assertEqual(report["strategies"]["quantitative"]["actions"], {"x0000": "buy"})
        self.assertEqual(report["strategies"]["ai_assisted"]["actions"], {"x0000": "cash_wait"})
        with self.assertRaisesRegex(ValueError, "判断済み"):
            forward.commit(self.source, self.root, first, evening(first))

        prepared = self.prepare(second)
        forward.write(self.root / "ledger" / str(second) / "news.json", news_for(second))
        forward.write(self.root / "ledger" / str(second) / "ai.json", ai_for(prepared))
        late = datetime.combine(date(2024, 6, 5), datetime.min.time(), JAPAN.timezone).replace(hour=9)
        with self.assertRaisesRegex(ValueError, "寄付き"):
            forward.commit(self.source, self.root, second, late)
        report = self.commit(second, ai_missing=False)
        held = D(report["strategies"]["quantitative"]["positions_before"]["x0000"])
        self.assertGreater(held, 0)
        self.assertEqual(report["strategies"]["ai_assisted"]["actions"], {"x0000": "buy"})
        self.assertEqual(report["strategies"]["buy_and_hold"]["target_shares"], {})

        scorecard = forward.score(self.source, self.root, date(2024, 6, 12))
        self.assertEqual(scorecard["scored_through"], "2024-06-12")
        five = scorecard["summary"]["5"]
        self.assertEqual(five["count"], 2)
        self.assertEqual(five["ai_count"], 1)
        self.assertEqual(five["direction_ai"], {"called": 1, "hits": 1, "flat_actual": 0})
        # The ai_missing day still counts for the quantitative forecast and the portfolio, not for the AI.
        self.assertEqual((five["quant_count"], five["ai_excluded"], five["ai_forecast_rate"]), (2, {"ai_missing": 1}, 0.5))
        self.assertEqual((scorecard["decision_days"], scorecard["unconfirmed"]), (2, []))
        self.assertEqual(scorecard["portfolio"]["issues"], [])
        strategies = scorecard["portfolio"]["strategies"]
        self.assertGreater(D(strategies["ai_assisted"]["positions"]["x0000"]), 0)
        self.assertEqual(len(strategies["buy_and_hold"]["trades"]), 1)
        json.dumps(scorecard)

    def test_etf_distributions_from_dividends_file_enter_scores_and_portfolio(self):
        config = dict(CONFIG, dividends=True)
        first = date(2024, 6, 3)
        report = forward.prepare(self.source, config, {}, first, evening(first))
        forward.write(self.root / "ledger" / str(first) / "input.json", report)
        forward.write(self.root / "ledger" / str(first) / "context.json", context_for(report))
        self.commit(first)
        forward.write(self.root / "dividends.json",
                      {"mkt00": [{"ex_date": "2024-06-06", "amount_yen": 5, "source": "test"}]})

        scorecard = forward.score(self.source, self.root, date(2024, 6, 12))
        self.assertEqual(scorecard["dividend_basis"]["mkt00"]["source"], "config.dividend_overrides")
        row = next(r for r in scorecard["outcomes"] if r["horizon"] == 5)
        self.assertAlmostEqual(row["total_pct"], row["actual_pct"])
        entry = next(b for b in self.source.records("/equities/bars/daily", dict(
            code="mkt00", **{"from": "2024-06-04", "to": "2024-06-04"})))["O"]
        self.assertAlmostEqual(row["excess_pct"] - row["excess_total_pct"], float(500 / entry), places=6)
        self.assertIsNotNone(scorecard["summary"]["5"]["mean_total_pct"])
        etf = scorecard["portfolio"]["strategies"]["topix_etf"]
        held = etf["positions"]["mkt00"]
        self.assertEqual(D(etf["metrics"]["dividend_income_yen"]), D(held) * 5)

    def test_tampered_decision_is_detected(self):
        first, second = date(2024, 6, 3), date(2024, 6, 4)
        self.prepare(first)
        report = self.commit(first)
        report["strategies"]["quantitative"]["positions_before"] = {"x0000": "5"}
        forward.write(self.root / "ledger" / str(first) / "decision.json", report)
        self.prepare(second)
        with self.assertRaisesRegex(ValueError, "seal.json に記録したファイル|再現できません"):
            forward.commit(self.source, self.root, second, evening(second), ai_missing=True)


class ReliabilityTests(unittest.TestCase):
    """Only decisions fixed before the next open are scored, and on the files as they were then."""

    FIRST, SECOND, END = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 12)

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        (self.root / "config.json").write_text(json.dumps(CONFIG))  # the root names its ledger version
        self.source = FakeSource()

    def tearDown(self):
        self.folder.cleanup()

    def day(self, day):
        return self.root / "ledger" / str(day)

    def prepare(self, day, news=True, ai=True, forecast=None):
        at = evening(day).replace(hour=17, minute=30)
        prepared = forward.prepare(self.source, CONFIG, {}, day, at)
        forward.write(self.day(day) / "input.json", prepared)
        forward.write(self.day(day) / "context.json", context_for(prepared, at.replace(minute=31)))
        if news:
            forward.write(self.day(day) / "news.json", news_for(day))
        if ai:
            forward.write(self.day(day) / "ai.json", ai_for(prepared, forecast))
        return prepared

    def commit(self, day, ai_missing=False, at=None):
        return forward.commit_day(self.source, self.root, day, lambda: at or evening(day), ai_missing)

    def test_a_day_without_decision_is_not_scored_but_listed(self):
        self.prepare(self.FIRST)  # input, news and ai, but never committed
        with self.assertRaisesRegex(ValueError, "確定済みの判断がありません（未確定 1 日）"):
            forward.score(self.source, self.root, self.END)
        self.prepare(self.SECOND)
        self.commit(self.SECOND)
        card = forward.score(self.source, self.root, self.END)
        self.assertEqual(card["decision_days"], 1)
        self.assertEqual([u["date"] for u in card["unconfirmed"]], [str(self.FIRST)])
        self.assertEqual({r["date"] for r in card["outcomes"]}, {str(self.SECOND)})
        self.assertEqual(card["summary"]["5"]["ai_count"], 1)

    def test_normal_and_ai_missing_days_are_scored_with_their_status(self):
        self.prepare(self.FIRST, news=False, ai=False)
        self.assertTrue(self.commit(self.FIRST, ai_missing=True)["ai_missing"])
        self.prepare(self.SECOND)
        self.assertFalse(self.commit(self.SECOND)["ai_missing"])
        card = forward.score(self.source, self.root, self.END)
        five = card["summary"]["5"]
        self.assertEqual((five["count"], five["quant_count"], five["ai_count"], five["ai_excluded"]),
                         (2, 2, 1, {"ai_missing": 1}))
        self.assertEqual(card["portfolio"]["issues"], [])
        self.assertEqual(len(card["portfolio"]["strategies"]["buy_and_hold"]["trades"]), 1)

    def test_files_changed_after_the_decision_stop_the_scoring(self):
        prepared = self.prepare(self.FIRST)
        self.commit(self.FIRST)
        forward.score(self.source, self.root, self.END)
        originals = {n: (self.day(self.FIRST) / f"{n}.json").read_text() for n in ("input", "context", "news", "ai")}
        changes = {
            "ai": ai_for(prepared, dict(FORECAST, **{"5": 9.0})),
            "news": dict(news_for(self.FIRST), author="someone else"),
            "context": context_for(prepared, events=[{"id": "x"}]),
            "input": dict(prepared, input=dict(prepared["input"], as_of="2024-06-03T15:00:00+09:00")),
        }
        for name, value in changes.items():
            forward.write(self.day(self.FIRST) / f"{name}.json", value)
            with self.assertRaisesRegex(ValueError, f"{self.FIRST}: {name}.json"):
                forward.score(self.source, self.root, self.END)
            (self.day(self.FIRST) / f"{name}.json").write_text(originals[name])
        config = dict(prepared, config=dict(prepared["config"], fee_bps=0))
        forward.write(self.day(self.FIRST) / "input.json", config)
        with self.assertRaisesRegex(ValueError, f"{self.FIRST}: input.json の config"):
            forward.score(self.source, self.root, self.END)

    def test_ai_added_after_an_ai_missing_decision_is_a_mismatch(self):
        prepared = self.prepare(self.FIRST, news=False, ai=False)
        self.commit(self.FIRST, ai_missing=True)
        forward.write(self.day(self.FIRST) / "ai.json", ai_for(prepared))
        with self.assertRaisesRegex(ValueError, f"{self.FIRST}: ai.json"):
            forward.score(self.source, self.root, self.END)
        with self.assertRaisesRegex(ValueError, f"{self.FIRST}: ai.json"):  # the next commit checks it too
            self.prepare(self.SECOND)
            self.commit(self.SECOND)

    def test_a_decision_dated_after_the_open_is_rejected(self):
        self.prepare(self.FIRST)
        decision = self.commit(self.FIRST)
        decision["committed_at"] = "2024-06-04T09:00:00+09:00"
        (self.day(self.FIRST) / "decision.json").unlink()
        forward.write(self.day(self.FIRST) / "decision.json", decision)
        with self.assertRaisesRegex(ValueError, "寄付き以降に確定"):
            forward.score(self.source, self.root, self.END)

    def test_news_and_ai_are_required_except_for_the_fallback_from_21(self):
        self.prepare(self.FIRST, news=True, ai=False)
        with self.assertRaisesRegex(ValueError, "ai.json と news.json の両方が必要"):
            self.commit(self.FIRST)
        five_pm = evening(self.FIRST).replace(hour=17, minute=35)
        with self.assertRaisesRegex(ValueError, "21:00 以降だけ"):
            self.commit(self.FIRST, ai_missing=True, at=five_pm)
        self.assertFalse((self.day(self.FIRST) / "decision.json").exists())
        with self.assertRaisesRegex(ValueError, "news.json と ai.json を置きません"):  # the mode is explicit
            self.commit(self.FIRST, ai_missing=True)
        (self.day(self.FIRST) / "news.json").unlink()
        self.assertTrue(self.commit(self.FIRST, ai_missing=True)["ai_missing"])

    def test_publication_is_checked_against_the_clock_after_the_build(self):
        self.prepare(self.FIRST)
        times = iter([datetime(2024, 6, 4, 8, 59, tzinfo=JAPAN.timezone),   # started before the open
                      datetime(2024, 6, 4, 9, 0, 30, tzinfo=JAPAN.timezone)])  # built after it
        with self.assertRaisesRegex(ValueError, "寄付きを過ぎたため、判断を公開しません"):
            forward.commit_day(self.source, self.root, self.FIRST, lambda: next(times))
        self.assertEqual(sorted(p.name for p in self.day(self.FIRST).iterdir()),
                         ["ai.json", "context.json", "input.json", "news.json"])
        # Checked at 08:59:59, but writing decision.json (sync included) ends at 09:00:01: removed again.
        clock = Clock([datetime(2024, 6, 4, 8, 55, tzinfo=JAPAN.timezone),
                       datetime(2024, 6, 4, 8, 59, 59, tzinfo=JAPAN.timezone)])
        with mock.patch("os.fsync", side_effect=lambda fd: clock.jump(datetime(2024, 6, 4, 9, 0, 1, tzinfo=JAPAN.timezone))):
            with self.assertRaisesRegex(ValueError, "decision.json の保存が翌営業日 2024-06-04 の寄付きを過ぎた"):
                forward.commit_day(self.source, self.root, self.FIRST, clock)
        self.assertEqual(sorted(p.name for p in self.day(self.FIRST).iterdir()),
                         ["ai.json", "context.json", "input.json", "news.json"])

    def test_a_second_run_cannot_replace_a_published_decision(self):
        self.prepare(self.FIRST)
        report = forward.commit(self.source, self.root, self.FIRST, evening(self.FIRST))
        self.commit(self.FIRST)  # the other run published first
        with self.assertRaisesRegex(ValueError, "作成済み"):
            forward.write(self.day(self.FIRST) / "decision.json", report, exclusive=True)

    def test_a_write_stopped_half_way_leaves_no_file(self):
        target = self.root / "ledger" / "x" / "decision.json"
        with mock.patch("os.fsync", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                forward.write(target, {"a": 1}, exclusive=True)
        self.assertEqual(list(target.parent.iterdir()), [])

    def test_a_symlinked_file_is_written_where_it_points(self):
        real = self.root / "records" / "scorecard.json"
        real.parent.mkdir()
        real.write_text("{}")
        link = self.root / "scorecard.json"
        link.symlink_to(real)
        forward.write(link, {"a": 1})
        self.assertTrue(link.is_symlink())
        self.assertEqual(forward.read(real), {"a": 1})

    def test_forecasts_need_every_horizon_as_a_finite_number_or_abstain(self):
        prepared = self.prepare(self.FIRST, ai=False)
        for bad in ({}, {"5": 1.0}, dict(FORECAST, **{"5": float("nan")}), dict(FORECAST, **{"5": True}),
                    dict(FORECAST, **{"5": None}), dict(FORECAST, **{"5": "1.0"}), dict(FORECAST, **{"240": 1.0})):
            with self.assertRaisesRegex(ValueError, "forecast_pct"):
                forward.validate_ai(prepared, ai_for(prepared, bad))
        forward.validate_ai(prepared, ai_for(prepared, dict(FORECAST, **{"120": forward.ABSTAIN})))

    def test_older_records_without_forecasts_are_read_as_not_recorded(self):
        prepared = self.prepare(self.FIRST, ai=False)
        old = ai_for(prepared)
        old["issues"]["x0000"]["forecast_pct"] = {"10": 1.0}  # written before every horizon was required
        forward.write(self.day(self.FIRST) / "ai.json", old)
        with mock.patch.object(forward, "validate_ai"):  # committed under the earlier, looser check
            self.commit(self.FIRST)
        five = forward.score(self.source, self.root, self.END)["summary"]["5"]
        self.assertEqual((five["count"], five["ai_count"], five["ai_excluded"]), (1, 0, {"not_recorded": 1}))
        self.assertIsNone(five["mae_ai"])


class SummaryTests(unittest.TestCase):
    def row(self, code, actual, ai, quant=0.5, status=None):
        return dict(date="2026-12-04", code=code, horizon=5, actual_pct=actual, excess_pct=0.0, total_pct=None,
                    excess_total_pct=None, quant_pct=quant, ai_pct=ai, ai_view="watch",
                    ai_status=status or ("forecast" if ai is not None else "abstained"))

    def test_ai_quant_and_zero_are_compared_on_the_same_rows(self):
        five = forward.summarize([self.row("a", 0.0, 2.0), self.row("b", 20.0, None)])["5"]
        self.assertEqual((five["compared_count"], five["mae_ai"], five["mae_zero_on_ai_rows"],
                          five["mae_quant_on_ai_rows"]), (1, 2.0, 0.0, 0.5))
        self.assertEqual((five["count"], five["ai_count"], five["ai_forecast_rate"], five["ai_excluded"]),
                         (2, 1, 0.5, {"abstained": 1}))
        self.assertEqual((five["mae_quant"], five["mae_zero"]), (10.0, 10.0))  # every row with a quant forecast

    def test_a_flat_outcome_is_not_a_hit_for_a_down_call(self):
        self.assertEqual(forward.direction_hits([(-1.0, 0.0)]), {"called": 1, "hits": 0, "flat_actual": 1})
        self.assertEqual(forward.direction_hits([(1.0, 0.0)]), {"called": 1, "hits": 0, "flat_actual": 1})
        self.assertEqual(forward.direction_hits([(-1.0, -0.5), (0.0, 3.0)]), {"called": 1, "hits": 1, "flat_actual": 0})


class RankTests(unittest.TestCase):
    def row(self, day, code, ai, excess, quant=0.0):
        return dict(date=day, code=code, horizon=5, ai_pct=ai, quant_pct=quant, excess_total_pct=excess)

    def test_ties_share_the_mean_rank(self):
        self.assertEqual(forward.ranks([3, 1, 3, 2]), [3.5, 1, 3.5, 2])

    def test_rank_ic_is_per_day_and_ignores_constant_forecasts(self):
        rows = [self.row("2026-12-04", c, ai, ex) for c, ai, ex in (("a", 1, 5), ("b", 0, 1), ("c", -1, -2))]
        rows += [self.row("2026-12-07", c, ai, ex) for c, ai, ex in (("a", 1, -3), ("b", 0, 0), ("c", -1, 4))]
        ic = forward.rank_ic(rows, "ai_pct")
        self.assertEqual((ic["days"], ic["positive_days"]), (2, 1))
        self.assertAlmostEqual(ic["mean"], 0.0)
        quant = forward.rank_ic(rows, "quant_pct")  # the same forecast for every issue says nothing
        self.assertEqual((quant["days"], quant["positive_share_of_all_days"]), (0, [0, 2]))
        self.assertIsNone(forward.rank_ic([], "ai_pct"))


if __name__ == "__main__":
    unittest.main()
