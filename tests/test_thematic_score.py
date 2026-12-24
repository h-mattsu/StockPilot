"""thematic-v1 forward scoring (docs/analysis/thematic/score.py) and GPT's records (gpt_records.py)."""

from datetime import date
import importlib.util
import json
from pathlib import Path
from unittest import TestCase

HERE = Path(__file__).resolve().parents[1] / "docs" / "analysis" / "thematic"


def module(name):
    spec = importlib.util.spec_from_file_location(f"thematic_{name}", HERE / f"{name}.py")
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)
    return found


score = module("score")
gpt = module("gpt_records")
D = date(2026, 12, 24)


class ScoreTest(TestCase):
    def test_horizon_is_the_last_session_on_or_before(self):
        sessions = [date(2027, 3, 23), date(2027, 3, 25)]
        self.assertEqual(score.horizon_day(sessions, D, 3), date(2027, 3, 23))
        self.assertIsNone(score.horizon_day(sessions[:1], D, 3))  # the calendar does not reach 3/24 yet

    def test_stop_by_the_low_or_the_open_and_the_close_reference(self):
        path = [(date(2027, 1, 5), 100, 101, 95, 99), (date(2027, 1, 6), 99, 99, 90, 91), (date(2027, 1, 7), 91, 99, 91, 98)]
        self.assertEqual(score.with_stop(path, 96), (96, date(2027, 1, 5), "stop"))
        self.assertEqual(score.with_stop(path, 101), (100, date(2027, 1, 5), "stop_open"))
        self.assertEqual(score.with_stop(path, 80), (98, date(2027, 1, 7), "horizon"))
        self.assertEqual(score.with_stop(path, None), (98, date(2027, 1, 7), "horizon"))
        self.assertEqual(score.with_close_stop(path, 96), (91, date(2027, 1, 6), "stop_close"))

    def test_dividends_actual_over_forecast_and_only_those_disclosed(self):
        reports = [
            dict(DiscDate="2026-11-09", CurPerType="2Q", CurPerEn="2026-09-30", CurFYEn="2027-03-31",
                 Div2Q="44.5", FDiv2Q="", FDivFY="44.5"),
            dict(DiscDate="2027-05-12", CurPerType="FY", CurPerEn="2027-03-31", CurFYEn="2027-03-31", DivFY="50"),
        ]
        self.assertEqual(score.dividend_events(reports, D)[date(2027, 3, 31)], (44.5, "estimated"))
        self.assertEqual(score.dividend_events(reports, date(2027, 6, 1))[date(2027, 3, 31)], (50.0, "actual"))
        sessions = [date(2027, 3, 29), date(2027, 3, 30), date(2027, 3, 31)]
        events = score.dividend_events(reports, D)
        self.assertEqual(score.paid(events, sessions, D, date(2027, 3, 29), lambda d: 1.0), (0.0, None))
        self.assertEqual(score.paid(events, sessions, D, date(2027, 3, 30), lambda d: 0.5), (22.25, "estimated"))

    def test_summary_by_verdict(self):
        rows = [dict(verdict="buy", ret_pct=10.0, excess_pct=4.0, sector_pct=8.0),
                dict(verdict="buy", ret_pct=-5.0, excess_pct=-11.0, sector_pct=None),
                dict(verdict="wait", ret_pct=None)]
        out = score.summary(rows)
        self.assertEqual(out["buy"], dict(n=2, ret_pct=2.5, excess_pct=-3.5, beat_1306=1, gain_loss_ratio=2.0,
                                          vs_sector_pct=2.0))
        self.assertNotIn("wait", out)


class GptRecordsTest(TestCase):
    def test_saved_records_follow_the_gpt_files(self):
        saved = {k: json.loads((HERE / f"record-2026-12-24-gpt-{k}.json").read_text(encoding="utf-8"))["rows"]
                 for k in ("s1", "s2", "s3")}
        s2 = gpt.rows(2)
        self.assertEqual((saved["s1"], saved["s2"], saved["s3"]), (gpt.rows(1), s2, gpt.stage3(s2)))
        changed = {r["code"]: (r["was"], r["verdict"]) for r in saved["s3"] if "was" in r and r["was"] != r["verdict"]}
        self.assertEqual(changed, {"1803": ("buy", "wait")})  # GPT moved only 清水建設 after reading Claude's records
