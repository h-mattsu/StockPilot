import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock

from stockpilot.evidence import collect
from stockpilot.market import DailyBar, JAPAN


class EvidenceTests(unittest.TestCase):
    def run_at(self, hour, minute=0, source=None):
        cutoff = datetime(2025, 5, 1, hour, minute, tzinfo=JAPAN.timezone)
        def fetch(url):
            if url.endswith("index.htm"):
                return '<tr><td>2025年5月1日</td><td><a href="decision.htm">当面の金融政策運営について</a></td></tr>'.encode()
            return """<!-- [START] CONTENT_2 --><p>政策の原文</p><p>以上</p>
                <dt>公表日時</dt><dd><ul><li>当面の金融政策運営について――5月1日（木）12:02</li>
                <li>翌日の資料</li></ul></dd>""".encode()
        return collect(source, "83060", cutoff, fetch)

    def test_publication_minute_and_partial_sources(self):
        early = self.run_at(12, 1)
        self.assertEqual(early["sources"]["social_news"]["status"], "no_match")
        report = self.run_at(12, 2)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["sources"]["prices"]["status"], "error")
        self.assertEqual(report["sources"]["social_news"]["items"][0]["excerpt"], "政策の原文")

    def test_price_availability_and_split(self):
        from datetime import timedelta
        source = Mock()
        def calendar(start, end, **kwargs):
            return {start + timedelta(days=i): (start + timedelta(days=i)).weekday() < 5
                    for i in range((end - start).days + 1)}
        def history(code, start, end, **kwargs):
            return {day: DailyBar(Decimal(50 if day == end else 100), Decimal(1000),
                                  Decimal("0.5") if day == end else Decimal(1), Decimal(20))
                    for day, trading in calendar(start, end).items() if trading}
        source.calendar.side_effect = calendar
        source.history.side_effect = history
        source.disclosures.return_value = []
        for hour, expected in [(11, "2025-04-30"), (17, "2025-05-01")]:
            price = self.run_at(hour, source=source)["sources"]["prices"]["items"][0]
            self.assertEqual(str(price["trade_date"]), expected)
            self.assertEqual(price["return_60_sessions_pct"], 0)

    def test_disclosure_cutoff_revision_and_unavailable_original(self):
        from dataclasses import replace
        from datetime import date
        from stockpilot.evidence import disclosures
        from stockpilot.fundamentals import Disclosure
        cutoff = datetime(2025, 5, 1, 12, tzinfo=JAPAN.timezone)
        statement = Disclosure("1", cutoff.replace(month=2), "3QFinancialStatements",
                               None, date(2024, 12, 31), None, None, None, ())
        review = replace(statement, number="2", published_at=cutoff.replace(month=2, day=10))
        revision = replace(statement, number="3", published_at=cutoff,
                           document_type="EarnForecastRevision")
        future = replace(revision, number="4", published_at=cutoff.replace(minute=1))
        source = Mock()
        source.disclosures.return_value = [review, future, revision, statement]
        items, missing = disclosures(source, "83060", cutoff, Mock(side_effect=OSError("offline")))
        self.assertEqual([r["id"] for r in items], ["disclosure:1", "disclosure:2", "disclosure:3"])
        self.assertEqual(sum("original PDF" in reason for reason in missing), 3)
        self.assertTrue(all("excerpt" not in r for r in items))

    def test_benchmark_keeps_other_results_if_one_symbol_fails(self):
        from datetime import date
        from unittest.mock import patch

        from stockpilot.evidence import benchmark_prices

        cutoff = datetime(2025, 5, 1, 23, tzinfo=JAPAN.timezone)
        reference = dict(id="stock", trade_date=date(2025, 5, 1), return_20_sessions_pct=Decimal(3),
                         return_60_sessions_pct=Decimal(4))
        benchmark = {**reference, "return_20_sessions_pct": Decimal(8), "return_60_sessions_pct": None}
        with patch("stockpilot.evidence.prices", side_effect=[OSError("offline"), ([benchmark], [])]):
            rows, missing = benchmark_prices(Mock(), ["13060", "94320"], cutoff, reference)
        self.assertEqual(rows[0]["id"], "benchmark:94320:2025-05-01")
        self.assertEqual(rows[0]["stock_minus_benchmark_20_pp"], -5)
        self.assertIsNone(rows[0]["stock_minus_benchmark_60_pp"])
        self.assertEqual(missing, ["13060: offline"])
