from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from stockpilot.fundamentals import recent_disclosures
from stockpilot.jquants import JQuantsMarketData
from stockpilot.market import JAPAN, DailyBar, Issue
from stockpilot.research import research_candidates


class ResearchTest(TestCase):
    def test_scan_data_is_reused_and_split_does_not_inflate_volume_or_return(self):
        trade = date(2026, 8, 3)
        dates = [trade - timedelta(days=offset) for offset in range(50, -1, -1)]
        session_days = [day for day in dates if day.weekday() < 5]
        previous = session_days[-2]
        prior = DailyBar(Decimal(100), Decimal(200000000), Decimal(1), Decimal(100))
        current = DailyBar(Decimal(53), Decimal(200000000), Decimal("0.5"), Decimal(200))
        peer = DailyBar(Decimal(102), Decimal(200000000), Decimal(1), Decimal(100))
        source = Mock()
        source.calendar.return_value = {day: day.weekday() < 5 for day in dates}
        source.issues.return_value = {"A": Issue("Candidate", True, "1"), "B": Issue("Peer", True, "1")}
        source.daily_bars.side_effect = [{"A": current, "B": peer}, {"A": prior, "B": prior}]
        source.history.return_value = {day: prior for day in session_days[-21:-2]}
        source.disclosures.return_value = []
        now = datetime(2026, 8, 4, 1, tzinfo=JAPAN.timezone)

        report = research_candidates(source, trade, now, set())
        item, = report["candidates"]

        self.assertEqual(report["status"], "completed")
        self.assertEqual(item["change_vs_peers_points"], Decimal(4))
        self.assertEqual(item["history"]["volume_ratio_20_sessions"], Decimal(1))
        self.assertEqual(item["history"]["change_5_sessions_percent"], Decimal(6))
        self.assertEqual(item["disclosures"], [])
        self.assertEqual(source.daily_bars.call_count, 2)
        self.assertEqual(source.history.call_args.args[2], previous - timedelta(days=1))

    def test_financial_forecast_uses_matched_year_and_scope_and_excludes_future(self):
        base = {"Code": "72030", "DiscTime": "15:00", "CurFYSt": "2026-04-01",
                "CurFYEn": "2027-03-31"}
        rows = [
            {**base, "DiscNo": "1", "DiscDate": "2026-05-01",
             "DocType": "FYFinancialStatements_Consolidated_JP", "NxtFYSt": "2026-04-01",
             "NxtFYEn": "2027-03-31", "NxFOP": "100", "NxFNCOP": "70"},
            {**base, "DiscNo": "2", "DiscDate": "2026-08-01",
             "DocType": "1QFinancialStatements_NonConsolidated_JP", "FOP": "80"},
            {**base, "DiscNo": "3", "DiscDate": "2026-08-03",
             "DocType": "EarnForecastRevision", "FOP": "120", "FNCOP": "60"},
            {**base, "DiscNo": "4", "DiscDate": "2026-08-04",
             "DocType": "EarnForecastRevision", "FOP": "999"},
        ]
        with patch.object(JQuantsMarketData, "_rows", return_value=iter(rows)):
            disclosures = JQuantsMarketData("test").disclosures("72030")
        day = date(2026, 8, 3)
        cutoff = datetime(2026, 8, 4, 1, tzinfo=JAPAN.timezone)
        result = recent_disclosures(disclosures, day, cutoff, day)
        report, = result
        self.assertEqual(report["disclosure"]["number"], "3")
        self.assertEqual(report["comparisons"][0]["forecast"]["metric"], "operating_profit")
        self.assertEqual(
            [(item["direction"], item["previous_amount"]) for item in report["comparisons"]],
            [("raised", Decimal(100)), ("lowered", Decimal(80))],
        )
