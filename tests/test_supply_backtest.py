from datetime import date
import unittest

from stockpilot import supply_backtest as sb


class StatisticsTests(unittest.TestCase):
    def test_ranks_share_ties_and_spearman(self):
        self.assertEqual(sb.ranks([3, 1, 3, 2]), [2.5, 0.0, 2.5, 1.0])
        self.assertAlmostEqual(sb.spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertAlmostEqual(sb.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        self.assertIsNone(sb.spearman([1, 1, 1], [1, 2, 3]))

    def test_thinned_t_takes_the_smallest_offset(self):
        series = [1.0, 2.0, 1.5, 2.5, 1.2, 2.2, 1.1, 2.4]
        expected = min(sb.t_value(series[0::2]), sb.t_value(series[1::2]))
        self.assertAlmostEqual(sb.thinned_t(series, 2), expected)

    def test_scores_flip_measures_expected_to_fall(self):
        rows = {"a": {"B1": 0.3, "S1": 5.0}, "b": {"B1": 0.1, "S1": -5.0}, "c": {"B1": 0.2, "S1": None}}
        score = sb.scores(rows, ["B1", "S1"])
        self.assertEqual(set(score), {"a", "b"})
        self.assertEqual(score["a"], 0.5)  # best momentum, worst margin build-up
        self.assertEqual(score["b"], 0.5)


class InputTests(unittest.TestCase):
    def test_revision_compares_forecasts_for_the_same_year(self):
        forecasts = sb.Forecasts()
        forecasts.add([
            {"Code": "1", "DiscDate": "2024-05-10", "DiscTime": "15:00", "CurFYEn": "2024-03-31", "FOP": "90",
             "NxtFYEn": "2025-03-31", "NxFOP": "100"},
            {"Code": "1", "DiscDate": "2024-08-09", "DiscTime": "15:00", "CurFYEn": "2025-03-31", "FOP": "120"},
            {"Code": "1", "DiscDate": "2024-09-02", "DiscTime": "18:00", "CurFYEn": "2025-03-31", "FOP": "60"},
        ])
        self.assertAlmostEqual(forecasts.revision("1", date(2024, 8, 20), date(2024, 6, 1)), 0.2)
        # Published after 17:00 on the decision day: not yet known.
        self.assertAlmostEqual(forecasts.revision("1", date(2024, 9, 2), date(2024, 6, 1)), 0.2)
        self.assertAlmostEqual(forecasts.revision("1", date(2024, 9, 3), date(2024, 6, 1)), -0.5)
        self.assertEqual(forecasts.revision("1", date(2024, 9, 3), date(2024, 9, 3)), 0.0)  # outside the window
        self.assertEqual(forecasts.revision("2", date(2024, 9, 3), date(2024, 6, 1)), 0.0)

    def test_short_reports_keep_each_holders_latest_within_90_days(self):
        reports = sb.ShortReports()
        reports.add([{"Code": "1", "SSName": "A", "FundName": "-", "DICName": "-", "DiscDate": "2024-01-05",
                      "ShrtPosToSO": "0.006"},
                      {"Code": "1", "SSName": "B", "FundName": "-", "DICName": "-", "DiscDate": "2024-03-01",
                       "ShrtPosToSO": "0.007"}])
        reports.add([{"Code": "1", "SSName": "A", "FundName": "-", "DICName": "-", "DiscDate": "2024-03-04",
                      "ShrtPosToSO": "0.004"}])
        self.assertAlmostEqual(reports.totals(date(2024, 3, 4))["1"], 0.011)
        self.assertNotIn("1", reports.totals(date(2024, 8, 1)))

    def test_strict_short_reports_match_the_daily_input(self):
        from datetime import datetime, time
        from stockpilot import supply
        from stockpilot.market import JAPAN

        def row(holder, disc, calc, ratio):
            return {"Code": "1", "SSName": holder, "FundName": "-", "DICName": "-", "DiscDate": disc,
                    "CalcDate": calc, "ShrtPosToSO": ratio}
        rows = [row("A", "2024-03-01", "2024-02-29", "0.0"),  # two reports disclosed together: the later
                row("A", "2024-03-01", "2024-02-28", "0.0105"),  # calculation date is the current position
                row("B", "2024-03-01", "2024-02-29", "0.006"),
                row("B", "2024-03-04", "2024-03-01", "0.009")]  # disclosed on the decision day at 18:00
        strict = sb.ShortReports(strict=True)
        loose = sb.ShortReports()
        for reports in (strict, loose):
            reports.add(rows[:3])
            reports.add(rows[3:])
        day = date(2024, 3, 4)
        self.assertAlmostEqual(strict.totals(day)["1"], 0.006)
        self.assertAlmostEqual(loose.totals(day)["1"], 0.0195)  # v1 as it was run
        cutoff = datetime.combine(day, time(17), JAPAN.timezone)
        self.assertEqual(float(supply.short_positions(rows, cutoff)["reported_short_pct_of_shares"]),
                         round(100 * strict.totals(day)["1"], 2))


class AvoidTests(unittest.TestCase):
    def test_week_ends_take_the_last_session_of_each_week(self):
        days = [date(2026, 12, d) for d in (1, 2, 4, 7, 8, 11)]
        self.assertEqual(sb.week_ends(days, date(2026, 12, 2), date(2026, 12, 10)), [date(2026, 12, 4), date(2026, 12, 8)])

    def test_neutral_ic_removes_sector_and_size(self):
        # Within each sector the less shorted issue does better: a positive IC that survives demeaning.
        rows = {f"{g}{i}": dict(S3=float(i), size=float((3 * i) % 5 + 1), sector=g) for g in "ab" for i in range(5)}
        returns = {f"{g}{i}": (5.0 if g == "a" else -5.0) - i for g in "ab" for i in range(5)}
        self.assertGreater(sb.neutral_ic(rows, returns, sorted(rows)), 0.9)


if __name__ == "__main__":
    unittest.main()
