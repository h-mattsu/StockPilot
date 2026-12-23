"""The US-drop ledger (idea 1 of docs/analysis/second-screen): what is frozen before the open, and how it is scored."""

from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from stockpilot import us_drop_ledger as drop
from stockpilot.market import JAPAN

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import daily_record as dr  # noqa: E402


def sessions_from(first, n):
    out, day = [], first
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


SESSIONS = sessions_from(date(2025, 1, 6), 262)
DAY = SESSIONS[-1]          # the session being decided; bars exist up to the one before
PREVIOUS = SESSIONS[-2]


def spx_series(last_move=-0.02):
    """S&P closes on the US weekday before each session, alternating +-1%, the last one ``last_move``."""
    out, level = {}, 5000.0
    for i, s in enumerate(SESSIONS):
        level *= 1 + (last_move if s == DAY else (0.01 if i % 2 else -0.01))
        out[s - timedelta(days=3 if s.weekday() == 0 else 1)] = level
    return out


def bars_for(betas, prices=None, turnover=1e9):
    """Bars whose opening gap is ``beta`` times the S&P move of the night before."""
    spx = spx_series()
    rows = {}
    level = {c: 1000.0 for c in betas}
    for i, s in enumerate(SESSIONS[:-1]):
        move = (drop.since_prev(spx, s, SESSIONS[i - 1]) or {}).get("change") if i else 0.0
        rows[s] = {}
        for c, b in betas.items():
            o = level[c] * (1 + b * (move or 0.0) + 0.0005 * ((i * 7 + int(c[:4])) % 5 - 2))
            close = o * 1.001
            price = (prices or {}).get(c, close)
            rows[s][c] = [o, o * 1.01, o * 0.99, close, 1000, turnover, price, 0, 0]
            level[c] = close
    return rows


class Choose(unittest.TestCase):
    def test_last_closes_strictly_before_each_tokyo_session(self):
        series = {date(2026, 12, 21): 100.0, date(2026, 12, 22): 98.0}
        move = drop.since_prev(series, date(2026, 12, 23), date(2026, 12, 22))
        self.assertEqual((move["date"], move["prev_date"]), ("2026-12-22", "2026-12-21"))
        self.assertAlmostEqual(move["change"], -0.02)
        self.assertEqual(drop.since_prev(series, date(2026, 12, 22), date(2026, 12, 22))["change"], 0.0)

    def test_the_top_fifth_by_beta_among_prime_stocks_within_the_price_cap(self):
        betas = {f"{1000 + i}0": i / 10 for i in range(10)}
        rows = bars_for(betas, prices={"10090": 6000.0})  # the steepest one costs 600,000 yen for 100 shares
        masters = {f"{s:%Y-%m}": {c: "0111" for c in betas} for s in SESSIONS}
        masters[f"{DAY:%Y-%m}"]["10080"] = "0112"           # standard market: left out
        universe, chosen = drop.choose(SESSIONS[:-1], rows, masters, spx_series(), DAY)
        self.assertNotIn("10090", universe)
        self.assertNotIn("10080", universe)
        self.assertEqual([s["code"] for s in chosen], ["10070", "10060"][:max(1, round(len(universe) * 0.2))])
        self.assertAlmostEqual(chosen[0]["beta"], 0.7, places=1)


class Record(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data, self.out = Path(self.tmp.name) / "swing", Path(self.tmp.name) / "ledger"
        betas = {f"{1000 + i}0": i / 10 for i in range(10)}
        rows = bars_for(betas)
        (self.data / "bars").mkdir(parents=True)
        (self.data / "master").mkdir()
        for s, r in rows.items():
            (self.data / "bars" / f"{s}.json").write_text(json.dumps(r))
        for month in {f"{s:%Y-%m}" for s in SESSIONS}:
            (self.data / "master" / f"{month}.json").write_text(json.dumps({c: "0111" for c in betas}))
        (self.data / "sessions.json").write_text(json.dumps([str(s) for s in SESSIONS[:-1]]))
        (self.data / "topix.json").write_text("{}")

    def run_at(self, hour, minute=0, spx=-0.02, dow=-0.015, dow_last=None):
        spx_values = spx_series(spx)
        dow_values = {d: v * 9 for d, v in spx_series(dow).items()}
        if dow_last is not None:
            dow_values = {d: v for d, v in dow_values.items() if d < dow_last}

        def series(fetch, name, scale):
            return spx_values if name == "SPX" else dow_values

        now = datetime.combine(DAY, time(hour, minute), JAPAN.timezone)
        return drop.record(self.data, self.out, DAY, now, None, series)

    def test_a_signal_morning_freezes_the_chosen_stocks(self):
        ledger = self.run_at(7)
        self.assertTrue(ledger["signal"])
        self.assertEqual(len(ledger["universe"]), 10)
        self.assertEqual([s["code"] for s in ledger["stocks"]], ["10090", "10080"])
        saved = json.loads((self.out / f"{DAY}.json").read_text())
        self.assertEqual(saved["stocks"], ledger["stocks"])
        with self.assertRaises(ValueError):  # written once
            self.run_at(7, 30)

    def test_a_quiet_morning_is_written_too_without_stocks(self):
        ledger = self.run_at(7, spx=-0.005)
        self.assertFalse(ledger["signal"])
        self.assertEqual((ledger["stocks"], ledger["universe"]), ([], []))
        self.assertTrue((self.out / f"{DAY}.json").exists())

    def test_only_the_dow_falling_is_not_a_signal(self):
        self.assertFalse(self.run_at(7, spx=-0.005, dow=-0.03)["signal"])

    def test_a_missing_close_is_waited_for_until_8_30_then_the_latest_known_one_is_used(self):
        us_day = DAY - timedelta(days=3 if DAY.weekday() == 0 else 1)
        self.assertIsNone(self.run_at(7, dow_last=us_day))
        self.assertFalse((self.out / f"{DAY}.json").exists())
        ledger = self.run_at(8, 40, dow_last=us_day)  # the Dow of last night never came: the older close is used
        self.assertIn(ledger["signal"], (True, False))
        self.assertNotEqual(ledger["us"]["dow"]["date"], str(us_day))

    def test_nothing_is_written_after_the_open_or_on_the_evening_before(self):
        with self.assertRaises(ValueError):
            self.run_at(9)
        with self.assertRaises(ValueError):
            drop.record(self.data, self.out, DAY, datetime.combine(PREVIOUS, time(21), JAPAN.timezone), None,
                        lambda *a: spx_series())
        self.assertFalse((self.out / f"{DAY}.json").exists())


class Score(unittest.TestCase):
    def test_open_to_the_third_close_against_every_stock_of_the_day(self):
        days = sessions_from(date(2026, 3, 2), 5)
        rows = {d: {} for d in days}
        for i, d in enumerate(days):
            rows[d]["10000"] = [100, 101, 99, 100 + i, 0, 0, 100, 0, 0]       # chosen: +2% to the 3rd close
            rows[d]["20000"] = [100, 100, 95, 100, 0, 0, 100, 0, 0]            # not chosen: flat, touches -3%
        ledger = dict(version=drop.LEDGER_VERSION, date=str(days[0]), signal=True,
                      stocks=[dict(code="10000")], universe=["10000", "20000"])
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, f"{days[0]}.json").write_text(json.dumps(ledger))
            Path(tmp, f"{days[1]}.json").write_text(json.dumps(dict(ledger, date=str(days[1]), signal=False)))
            with mock.patch("stockpilot.swing_data.load",
                            return_value=(days, lambda: iter(rows.items()), {}, {})):
                report = drop.score("unused", tmp)
        self.assertEqual((report["files"], report["signal_days"]), (2, 1))
        day = report["days"][0]
        self.assertAlmostEqual(day["day3_pct"], 2.0)
        self.assertAlmostEqual(day["vs_all_pct"], 1.0)
        self.assertEqual(day["touch_share"], 0.0)
        self.assertEqual(report["verdict"], "記録中（1/30日）")


class DailyRun(unittest.TestCase):
    def test_the_morning_run_freezes_the_file_once_and_only_before_the_open(self):
        day = date(2026, 12, 24)
        at = lambda h, m=0: datetime.combine(day, time(h, m), JAPAN.timezone)
        with tempfile.TemporaryDirectory() as tmp:
            records = Path(tmp)
            path = records / "us-drop-ledger" / f"{day}.json"

            def record(*args):
                path.parent.mkdir(exist_ok=True)
                path.write_text("{}")
                return True

            with mock.patch.object(dr, "RECORDS", records), mock.patch.object(dr, "cli", side_effect=record) as cli:
                self.assertEqual(dr.check_us_drop(at(6, 59), [day], {}), [])
                self.assertEqual(dr.check_us_drop(at(9), [day], {}), [])
                self.assertEqual(dr.check_us_drop(at(7), [date(2026, 12, 23)], {}), [])
                cli.assert_not_called()
                self.assertEqual(dr.check_us_drop(at(7), [day], {}), [path])
                cli.assert_called_once_with("us-drop", "record", "--date", "2026-12-24")
                # saved but not committed by a stopped run: committed by the next run before the open
                self.assertEqual(dr.check_us_drop(at(8, 40), [day], {path.resolve(): "??"}), [path])
                self.assertEqual(dr.check_us_drop(at(8, 40), [day], {}), [])
                self.assertEqual(cli.call_count, 1)
                self.assertTrue(dr.protected(path.resolve()))
                self.assertFalse(dr.protected((records / "us-drop-ledger" / "scorecard.json").resolve()))


if __name__ == "__main__":
    unittest.main()
