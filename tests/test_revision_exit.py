import unittest
from datetime import date

from stockpilot import revision_exit as rx


def row(code, day, fop, fy="2020-03-31", doc="EarnForecastRevision", t="15:00:00", nx=None, nx_fy="2020-03-31"):
    return dict(Code=code, DiscDate=day, DiscTime=t, DiscNo=day + code, DocType=doc, CurFYEn=fy,
                NxtFYEn=nx_fy if nx is not None else "", FOP=fop, NxFOP=nx or "", FNCOP="", NxFNCOP="")


class FindCutsTest(unittest.TestCase):
    def test_a_cut_needs_a_positive_previous_and_twenty_percent(self):
        cuts, _ = rx.find_cuts([row("A", "2019-05-10", "100"), row("A", "2019-08-10", "81"),
                                row("A", "2019-11-10", "60"), row("B", "2019-05-10", "-10"),
                                row("B", "2019-08-10", "-50")])
        self.assertEqual([(c["code"], c["disc_date"], c["previous"], c["new"]) for c in cuts],
                         [("A", "2019-11-10", 81.0, 60.0)])

    def test_next_year_forecast_in_full_year_results_is_the_previous_value(self):
        cuts, _ = rx.find_cuts([row("A", "2019-05-10", "50", fy="2019-03-31", nx="100"),
                                row("A", "2019-08-10", "-5", fy="2020-03-31")])
        self.assertEqual(len(cuts), 1)
        self.assertEqual(cuts[0]["fy_end"], "2020-03-31")

    def test_withdrawal_is_counted_but_not_a_cut(self):
        cuts, withdrawals = rx.find_cuts([row("A", "2020-02-10", "100"), row("A", "2020-04-28", "")])
        self.assertEqual((cuts, withdrawals), ([], 1))

    def test_nonconsolidated_series_is_used_only_without_consolidated_forecasts(self):
        a = row("N", "2019-05-10", "")
        a["FNCOP"] = "100"
        b = row("N", "2019-08-10", "")
        b["FNCOP"] = "70"
        self.assertEqual(len(rx.find_cuts([a, b])[0]), 1)
        c = row("N", "2019-09-10", "200")
        self.assertEqual(len(rx.find_cuts([a, b, c])[0]), 0)   # has consolidated: parent-only cut ignored


class ExecutionTest(unittest.TestCase):
    sessions = [date(2020, 4, d) for d in (27, 28, 30)] + [date(2020, 5, 1)]
    index = {d: n for n, d in enumerate(sessions)}

    def test_before_the_open_trades_the_same_day_otherwise_the_next(self):
        cut = dict(disc_date="2020-04-28", disc_time="08:30:00")
        self.assertEqual(rx.executable_index(cut, self.sessions, self.index), 1)
        cut["disc_time"] = "15:00:00"
        self.assertEqual(rx.executable_index(cut, self.sessions, self.index), 2)
        holiday = dict(disc_date="2020-04-29", disc_time="08:00:00")
        self.assertEqual(rx.executable_index(holiday, self.sessions, self.index), 2)


class SummaryTest(unittest.TestCase):
    def test_too_few_events_are_not_assessable(self):
        events = [dict(disc_date=f"2019-0{m}-01", A=-1.0, H=-5.0, E=1.0) for m in range(1, 10)]
        out = rx.summarize(events)
        self.assertIn("評価不能", out["adopted"])
        self.assertEqual(out["a_better_than_h"], "9/9")


if __name__ == "__main__":
    unittest.main()
