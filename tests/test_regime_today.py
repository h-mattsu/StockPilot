"""The morning's market type tab: classification with missing values, marks of watched stocks, Yahoo's last close."""

from datetime import date, datetime, time
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from stockpilot import regime_today as rt
from stockpilot import watch_publish as wp
from stockpilot.market import JAPAN
from stockpilot.overseas import NEW_YORK

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import daily_record as dr  # noqa: E402

REGIMES = rt.read_map()["regimes"]


def moves(**kw):
    return {k: dict(date="2026-12-22", value=1.0, change=v) for k, v in kw.items()}


CALM = dict(spx=0.001, djia=0.001, nasdaq=0.001, sox=0.002, vix=0.1, us10y=0.01, usdjpy=0.0005)


class Classify(unittest.TestCase):
    def kind(self, values):
        regime, provisional, undecided = rt.classify(REGIMES, values)
        return regime["id"], provisional, undecided

    def test_every_value_known(self):
        self.assertEqual(self.kind(moves(**CALM))[:2], ("calm", False))
        self.assertEqual(self.kind(moves(**dict(CALM, spx=-0.02, djia=-0.015)))[:2], ("us_broad_down", False))
        self.assertEqual(self.kind(moves(**dict(CALM, sox=-0.0457, nasdaq=-0.0108, spx=-0.0042, djia=-0.0004)))[:2],
                         ("sox_only_down", False))

    def test_a_missing_value_makes_the_kinds_that_need_it_undecided(self):
        values = moves(**{k: v for k, v in CALM.items() if k != "us10y"})
        regime, provisional, undecided = self.kind(values)
        self.assertEqual((regime, provisional), ("other", True))   # calm needs all six values
        self.assertIn("rate_up", undecided)
        self.assertIn("calm", undecided)

    def test_a_kind_ruled_out_by_a_known_value_is_not_undecided(self):
        values = moves(spx=0.001, djia=0.001)   # SOX missing, but the S&P alone rules out a US-wide drop
        self.assertNotIn("us_broad_down", rt.classify(REGIMES, values)[2])
        self.assertIn("sox_only_down", rt.classify(REGIMES, values)[2])

    def test_a_us_close_older_than_last_night_counts_as_missing(self):
        data = {"spx": {date(2026, 12, 21): 100.0, date(2026, 12, 22): 99.0},
                "nasdaq": {date(2026, 12, 18): 100.0, date(2026, 12, 21): 99.0},     # last night's not in yet
                "usdjpy": {date(2026, 12, 21): 160.0, date(2026, 12, 22): 161.0}}
        out = rt.changes(data, date(2026, 12, 23), date(2026, 12, 22), date(2026, 12, 22))
        self.assertIn("spx", out)
        self.assertNotIn("nasdaq", out)
        self.assertAlmostEqual(out["usdjpy"]["change"], 161 / 160 - 1)


class Marks(unittest.TestCase):
    def setUp(self):
        self.feats = {f"{1000 + i}0": dict(beta_spx=i, beta_usdjpy=i, vol20=i, range20=i, ret20=i, above_sma20=True)
                      for i in range(10)}
        self.day = date(2026, 12, 23)

    def regime(self, rid):
        return next(r for r in REGIMES if r["id"] == rid)

    def test_us_wide_drop_points_at_the_stocks_that_follow_the_us(self):
        out = rt.marks(self.regime("us_broad_down"), self.feats, {}, ["10090", "10000"], self.day)
        self.assertIn("見る：米国に連動しやすい（上位20%）", out["10090"])
        self.assertNotIn("10000", out)

    def test_calm_marks_quiet_and_wild_stocks_and_the_common_notes(self):
        fins = {"10000": dict(disc=date(2026, 12, 10), eqar=0.5, op_margin=0.1, fop_growth=0.0, revision=None)}
        out = rt.marks(self.regime("calm"), self.feats, fins, ["10000", "10090"], self.day)
        self.assertIn("見る：値動きが小さい（−1%の指値向き）", out["10000"])
        self.assertTrue(any(m.startswith("注意：12/10") for m in out["10000"]))
        self.assertIn("避ける：値動きが大きい（3日持たない）", out["10090"])
        self.assertIn("注意：1日の値幅が大きく −3%に触れやすい", out["10090"])

    def test_no_view_of_an_undecided_kind(self):
        out = rt.marks(None, self.feats, {}, ["10090"], self.day)
        self.assertEqual(out, {"10090": ["注意：1日の値幅が大きく −3%に触れやすい"]})


class Yahoo(unittest.TestCase):
    def chart(self, closes, meta_time, meta_price):
        stamps = [int(datetime(2026, 12, d, 9, 30, tzinfo=NEW_YORK).timestamp()) for d in (18, 21, 22)]
        body = dict(chart=dict(result=[dict(timestamp=stamps, indicators=dict(quote=[dict(close=closes)]),
                                             meta=dict(regularMarketTime=int(meta_time.timestamp()),
                                                       regularMarketPrice=meta_price))]))
        return lambda url: json.dumps(body).encode()

    def test_the_last_close_comes_from_the_quote_when_the_bar_has_none(self):
        now = datetime(2026, 12, 23, 7, 0, tzinfo=JAPAN.timezone)
        fetch = self.chart([100.0, 101.0, None], datetime(2026, 12, 22, 16, 30, tzinfo=NEW_YORK), 99.0)
        self.assertEqual(rt.yahoo_series(fetch, "X", now)[date(2026, 12, 22)], 99.0)

    def test_a_quote_during_the_session_is_not_a_close(self):
        now = datetime(2026, 12, 23, 1, 0, tzinfo=JAPAN.timezone)   # 11:00 in New York on 12/22
        fetch = self.chart([100.0, 101.0, 102.0], datetime(2026, 12, 22, 11, 0, tzinfo=NEW_YORK), 99.0)
        self.assertNotIn(date(2026, 12, 22), rt.yahoo_series(fetch, "X", now))


class Publish(unittest.TestCase):
    def test_the_tab_is_copied_once_per_change(self):
        day = date(2026, 12, 24)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "data" / "watch"
            folder.mkdir(parents=True)
            (folder / "doc.json").write_text(json.dumps(dict(doc_id="d", node="main", regime_node="tab2")))
            (folder / f"{day}-regime.md").write_text("## 今日は「落ち着いた日」\n\n- 見る：x\n")
            runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="PUBLISHED rev=3", stderr=""))
            with mock.patch.object(wp, "claude_binary", return_value="claude"):
                self.assertTrue(wp.publish_regime(tmp, day, lambda m: None, runner))
                self.assertTrue(wp.publish_regime(tmp, day, lambda m: None, runner))
            self.assertEqual(runner.call_count, 1)
            text = runner.call_args[0][0][2]
            self.assertIn('"id": "tab2"', text)
            self.assertNotIn('"id": "main"', text)
            self.assertIn("<h2>今日は「落ち着いた日」</h2>", (folder / f"{day}-regime-body.html").read_text())

    def test_no_tab_in_the_doc_config_means_nothing_to_copy(self):
        day = date(2026, 12, 24)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "data" / "watch"
            folder.mkdir(parents=True)
            (folder / "doc.json").write_text(json.dumps(dict(doc_id="d", node="main")))
            (folder / f"{day}-regime.md").write_text("x\n")
            self.assertFalse(wp.publish_regime(tmp, day, lambda m: None, mock.Mock()))


class DailyRun(unittest.TestCase):
    def test_runs_at_each_morning_run_of_a_session_day(self):
        day = date(2026, 12, 24)
        at = lambda h, m=0: datetime.combine(day, time(h, m), JAPAN.timezone)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "doc.json").write_text("{}")
            with mock.patch.object(dr, "WATCH", Path(tmp)), mock.patch.object(dr, "cli") as cli:
                dr.check_regime_page(at(6, 59), [day])
                dr.check_regime_page(at(9), [day])
                dr.check_regime_page(at(7), [date(2026, 12, 23)])
                cli.assert_not_called()
                dr.check_regime_page(at(7), [day])
                dr.check_regime_page(at(8, 40), [day])
                self.assertEqual(cli.call_count, 2)
                cli.assert_called_with("regime-page", "--date", "2026-12-24", "--publish")


if __name__ == "__main__":
    unittest.main()
