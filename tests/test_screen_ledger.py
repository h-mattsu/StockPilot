from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from stockpilot import screen_ledger as ranking
from stockpilot.candidates import ScreenRules
from stockpilot.market import JAPAN, Issue, PriceSnapshot, Valuation

D = Decimal
SESSIONS = [date(2026, 1, 1) + timedelta(days=i) for i in range(200)]
DAY = SESSIONS[130]
CODES = ("A", "B", "C", "D", "E")
RULES = ScreenRules(min_turnover_yen=D(1), max_lot_cost_yen=None, top=2)


class Source:
    """Five stocks. Higher letters have stronger momentum and, after ``DAY``, rise more."""

    def __init__(self):
        self.calls = 0

    def calendar(self, start, end):
        return {d: True for d in SESSIONS if start <= d <= end}

    def issues(self, day):
        return {c: Issue(c, True, f"S{c}") for c in CODES} | {"ETF": Issue("ETF", False)}

    def valuations(self, day):
        return {c: Valuation(None, D(100), None, D(10), D(1), None, D("0.1"), D(1000)) for c in CODES}

    def price_snapshot(self, day):
        self.calls += 1
        i = SESSIONS.index(day)
        rows = {}
        for n, code in enumerate(CODES, start=1):
            before = D(100) + n * min(i, 130) / D(10)  # momentum rises with n up to DAY
            after = before * (1 + D(n) / 100 * max(0, i - 131))
            price = before if i <= 131 else after
            rows[code] = PriceSnapshot(price, price, D(1000), price if i != 131 else before)
        rows["13060"] = PriceSnapshot(D(100), D(100), D(1000), D(100))
        return rows


def evening(day):
    return datetime.combine(day, time(18), JAPAN.timezone)


class ScreenLedgerTest(TestCase):
    def test_record_rejects_before_the_data_cut(self):
        with self.assertRaisesRegex(ValueError, "17時"):
            ranking.record(Source(), DAY, datetime.combine(DAY, time(16), JAPAN.timezone), RULES)

    def test_frozen_ranking_replays_from_raw_and_is_not_overwritten(self):
        ledger, raw = ranking.record(Source(), DAY, evening(DAY), RULES)
        self.assertEqual(set(ledger["rows"]), set(CODES))      # every eligible stock, not only the top
        self.assertEqual(ledger["top"], ["E", "D"])
        self.assertFalse(ledger["late"])
        self.assertNotIn("ETF", raw["issues"])
        with TemporaryDirectory() as folder:
            root, data = Path(folder, "ledger"), Path(folder, "data")
            ranking.write_day(root, data, ledger, raw)
            self.assertTrue(ranking.verify(root, data, DAY))
            with self.assertRaisesRegex(ValueError, "上書き"):
                ranking.write_day(root, data, ledger, raw)
            saved = json.loads((root / f"{DAY}.json").read_text())
            saved["rows"]["A"][0] = 0.99                     # tampered score
            (root / f"{DAY}.json").write_text(json.dumps(saved))
            self.assertFalse(ranking.verify(root, data, DAY))
            for key, value in (("top", ["D", "E"]), ("status", "late"), ("excluded", {"low_turnover": 1}), ("eligible", 4)):  # review 8
                changed = dict(json.loads(json.dumps(ledger, default=str)), **{key: value})
                (root / f"{DAY}.json").write_text(json.dumps(changed))
                self.assertFalse(ranking.verify(root, data, DAY), key)

    def test_a_raw_file_without_its_ranking_is_replaced_on_the_next_write(self):  # review 8
        ledger, raw = ranking.record(Source(), DAY, evening(DAY), RULES)
        with TemporaryDirectory() as folder:
            root, data = Path(folder, "ledger"), Path(folder, "data")
            ranking.write_day(root, data, ledger, raw)
            (root / f"{DAY}.json").unlink()  # as if stopped between the two files
            ranking.write_day(root, data, ledger, raw)
            self.assertTrue(ranking.verify(root, data, DAY))
            self.assertEqual([p.name for p in Path(folder).rglob(".*") if p.suffix != ".lock"], [])  # no temp files

    def test_a_failed_ranking_write_leaves_only_a_raw_file_that_is_replaced(self):  # 3rd review 7
        ledger, raw = ranking.record(Source(), DAY, evening(DAY), RULES)
        with TemporaryDirectory() as folder:
            root, data = Path(folder, "ledger"), Path(folder, "data")
            with patch.object(ranking, "publish", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    ranking.write_day(root, data, ledger, raw)
            self.assertFalse((root / f"{DAY}.json").exists())
            self.assertTrue((data / f"{DAY}.json.gz").exists())
            ranking.write_day(root, data, ledger, raw)  # the next run can record the day
            self.assertTrue(ranking.verify(root, data, DAY))

    def test_two_writers_at_once_never_pair_a_ranking_with_the_other_raw_file(self):  # 4th review 7
        import threading
        import time as clock
        ledger, raw = ranking.record(Source(), DAY, evening(DAY), RULES)
        other = dict(raw, extra="another run")
        real = ranking.publish

        def slow(*args, **kwargs):  # widen the window between the raw file and the ranking
            clock.sleep(0.2)
            return real(*args, **kwargs)
        with TemporaryDirectory() as folder, patch.object(ranking, "publish", side_effect=slow):
            root, data = Path(folder, "ledger"), Path(folder, "data")
            errors = []

            def write(item):
                try:
                    ranking.write_day(root, data, ledger, item)
                except ValueError as err:
                    errors.append(err)
            threads = [threading.Thread(target=write, args=(item,)) for item in (raw, other)]
            for thread in threads:
                thread.start()
                clock.sleep(0.05)
            for thread in threads:
                thread.join()
            self.assertEqual(len(errors), 1)
            self.assertTrue(ranking.verify(root, data, DAY))

    def test_recording_after_the_next_open_is_flagged_late(self):
        ledger, _ = ranking.record(Source(), DAY, evening(SESSIONS[131]), RULES)
        self.assertTrue(ledger["late"])

    def test_score_measures_rank_ic_quantiles_and_top_versus_benchmarks(self):
        ledger, raw = ranking.record(Source(), DAY, evening(DAY), RULES)
        with TemporaryDirectory() as folder:
            ranking.write_day(folder, Path(folder, "data"), ledger, raw)
            report = ranking.score(Source(), folder, SESSIONS[139], fee_bps=0)
        five = next(r for r in report["outcomes"] if r["horizon"] == 5)
        self.assertEqual(five["rank_ic"], 1.0)
        self.assertEqual(five["quantile_mean_pct"], sorted(five["quantile_mean_pct"]))
        self.assertGreater(five["top_pct"], five["eligible_pct"])
        self.assertEqual(five["topix_pct"], 0.0)
        self.assertEqual(sorted(report["summary"]["candidate-screen-v1"]), ["5"])  # 10 sessions not matured

    def test_score_labels_each_day_with_the_topix_regime(self):
        ledger, raw = ranking.record(Source(), DAY, evening(DAY), RULES)

        class WithTopix(Source):
            def records(self, path, params):
                self.asked = (path, params)
                start = date.fromisoformat(params["from"])
                # 250 rising closes ending on DAY: the last close is above its 200-session average
                return [dict(Date=str(DAY - timedelta(days=249 - k)), C=1000 + k) for k in range(250)
                        if DAY - timedelta(days=249 - k) >= start]

        source = WithTopix()
        with TemporaryDirectory() as folder:
            ranking.write_day(folder, Path(folder, "data"), ledger, raw)
            report = ranking.score(source, folder, SESSIONS[139], fee_bps=0)
            plain = ranking.score(Source(), folder, SESSIONS[139], fee_bps=0)
        self.assertEqual(source.asked[0], "/indices/bars/daily/topix")
        five = next(r for r in report["outcomes"] if r["horizon"] == 5)
        self.assertIs(five["topix_above_sma200"], True)
        regime = report["summary"]["candidate-screen-v1"]["5"]["by_regime"]
        self.assertEqual(list(regime), ["above_sma200"])
        self.assertEqual(regime["above_sma200"]["days"], 1)
        self.assertIsNone(plain["outcomes"][0]["topix_above_sma200"])   # no index source: unlabeled
        self.assertEqual(plain["summary"]["candidate-screen-v1"]["5"]["by_regime"], {})

    def test_episodes_end_after_twenty_sessions_above_the_average(self):
        positions = {f"d{n}": n for n in range(60)}
        flags = {d: (5 <= n <= 8 or 20 <= n <= 22 or 50 <= n <= 51) is False for d, n in positions.items()}
        runs = ranking.episodes(flags, positions)
        self.assertEqual([[positions[d] for d in r] for r in runs], [[5, 6, 7, 8, 20, 21, 22], [50, 51]])

    def test_rule_g_scores_minus_top_on_down_days_with_equal_episode_weights(self):
        positions = {f"d{n:03}": n for n in range(200)}
        down = {0, 1, 60, 61, 62, 63, 140}          # three episodes
        flags = {d: n not in down for d, n in positions.items()}
        rows = [dict(date=d, horizon=60, rule_version="v", top_pct=(-2.0 if n < 60 else 1.0 if n < 140 else -4.0))
                for d, n in positions.items()]
        g = ranking.regime_rule_g(rows, flags, positions)
        self.assertEqual(len(g["episodes"]), 3)
        zero = g["v"]["series"][0]          # offset 0: days 0, 60, 140 → one per episode
        self.assertEqual(zero["episodes"], 3)
        self.assertAlmostEqual(zero["mean_g_minus_h_pct"], round((2.0 - 1.0 + 4.0) / 3, 3))
        self.assertEqual(g["v"]["series"][2]["episodes"], 1)    # offset 2: only day 62
        self.assertIn("adopted", g["v"])
        few = ranking.regime_rule_g(rows, {d: n not in {0, 1} for d, n in positions.items()}, positions)
        self.assertIn("判定前", few["v"]["verdict"])

    def test_cached_forecasts_refuse_a_window_with_a_missing_session(self):
        sessions = [DAY - timedelta(days=k) for k in (2, 1, 0)]
        with TemporaryDirectory() as folder:
            import gzip
            row = dict(Code="AAAA0", DiscDate=str(sessions[2]), DiscTime="15:00", DiscNo="1", CurFYEn="2027-03-31",
                       FOP="100", FOdP="", FNP="80")
            for d in sessions[1:]:
                with gzip.open(Path(folder, f"{d}.json.gz"), "wt") as f:
                    json.dump([row] if d == sessions[2] else [], f)
            self.assertIsNone(ranking.cached_forecasts(folder, sessions, DAY))
            found = ranking.cached_forecasts(folder, sessions[1:], DAY)
        self.assertEqual([f.code for f in found], ["AAAA0"])

    def test_due_days_catch_up_recent_unrecorded_sessions_after_the_data_cut(self):
        days = [date(2026, 12, d) for d in (1, 2, 3, 4)]
        self.assertEqual(ranking.LEDGER_START, days[0])
        now = datetime.combine(days[3], time(16), JAPAN.timezone)   # 12/4 data not out yet
        self.assertEqual(ranking.due_days(days, {days[0]}, now), days[1:3])
        self.assertEqual(ranking.due_days(days, set(), now, limit=1), [days[2]])
        self.assertEqual(ranking.due_days(days, set(), now, start=days[2]), [days[2]])
