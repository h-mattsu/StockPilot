from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from stockpilot.analysis import analyze_stock
from stockpilot.market import JAPAN, DailyBar


DAY = date(2026, 8, 3)
PREVIOUS = date(2026, 7, 31)
NOW = datetime(2026, 8, 3, 17, tzinfo=JAPAN.timezone)
BAR = DailyBar(Decimal(1000), Decimal(200000000), Decimal(1))


def verdict(decision, *, lookback=None, evidence=()):
    return {
        "decision": decision,
        "reason": "比較材料を確認する",
        "lookback_days": lookback,
        "evidence_ids": list(evidence),
        "counter_evidence_ids": [],
    }


class StockAnalysisTest(TestCase):
    def setUp(self):
        self.source = Mock()
        self.source.calendar.return_value = {
            DAY: True, DAY - timedelta(days=1): False,
            DAY - timedelta(days=2): False, PREVIOUS: True,
        }
        self.source.history.side_effect = [
            {PREVIOUS: BAR, DAY: BAR}, {PREVIOUS - timedelta(days=1): BAR},
        ]
        self.model = Mock()

    def analyze(self, **kwargs):
        return analyze_stock(self.source, self.model, "72030", DAY, NOW, "値動きは？", **kwargs)

    def test_uses_verified_market_fact_after_enrichment(self):
        self.model.evaluate.side_effect = [
            verdict("request_history", lookback=30),
            verdict("watch", evidence=["average_turnover_30d", "change"]),
        ]
        result = self.analyze()
        self.assertEqual(result.status, "watch")
        self.assertEqual(result.evidence[0].value, Decimal(200000000))
        self.assertEqual(result.evidence[1].from_date, PREVIOUS)
        self.assertEqual(result.evidence[1].value, Decimal(0))
        request = result.data_requests[0]
        self.assertEqual((request.from_date, request.to_date),
                         (DAY - timedelta(days=30), PREVIOUS - timedelta(days=1)))
        self.assertEqual(self.source.history.call_args.args, ("72030", request.from_date, request.to_date))

    def test_market_controls_availability_and_currency_of_all_price_facts(self):
        market = replace(
            JAPAN, timezone=ZoneInfo("America/New_York"), daily_data_time=time(17), currency="USD"
        )
        question = "値動きは？"
        waiting = analyze_stock(self.source, self.model, "TEST", DAY, NOW, question, market=market)
        self.assertEqual(waiting.reason_code, "not_ready")
        self.source.calendar.assert_not_called()

        self.model.evaluate.side_effect = [
            verdict("request_history", lookback=30),
            verdict("watch", evidence=["close", "turnover", "average_turnover_30d", "change"]),
        ]
        result = analyze_stock(
            self.source, self.model, "TEST", DAY, market.available_from(DAY), question, market=market
        )
        self.assertEqual(result.status, "watch")
        self.assertEqual([fact.unit for fact in result.evidence], ["USD", "USD", "USD", "percent"])

    def test_refuses_invented_fact_or_out_of_scope_request_before_fetch(self):
        for invalid in (verdict("watch", evidence=["invented"]),
                        verdict("request_history", lookback=365)):
            with self.subTest(invalid=invalid):
                self.source.history.reset_mock(side_effect=True)
                self.source.history.return_value = {PREVIOUS: BAR, DAY: BAR}
                self.model.evaluate.return_value = invalid
                self.assertEqual(self.analyze().reason_code, "invalid_model_response")
                self.source.history.assert_called_once()

    def test_limited_or_duplicate_requests_do_not_fetch_again(self):
        for limit, reason in [(1, "fetch_limit"), (2, "history_already_checked")]:
            with self.subTest(limit=limit):
                self.source.history.reset_mock()
                self.source.history.side_effect = [
                    {PREVIOUS: BAR, DAY: BAR}, {PREVIOUS - timedelta(days=1): BAR},
                ]
                self.model.evaluate.return_value = verdict("request_history", lookback=30)
                self.assertEqual(self.analyze(max_fetches=limit).reason_code, reason)
                self.assertEqual(self.source.history.call_count, 2)

    def test_no_new_data_leaves_a_hold_reason(self):
        self.source.history.side_effect = [{PREVIOUS: BAR, DAY: BAR}, {}]
        self.model.evaluate.return_value = verdict("request_history", lookback=30)
        self.assertEqual(self.analyze().reason_code, "no_new_evidence")
        self.model.evaluate.assert_called_once()

    def test_missing_previous_trading_day_does_not_use_stale_price(self):
        self.source.history.side_effect = [{DAY: BAR}]
        self.assertEqual(self.analyze().reason_code, "base_data_unavailable")
        self.model.evaluate.assert_not_called()

    def test_result_returned_after_the_deadline_is_not_accepted(self):
        self.model.evaluate.return_value = verdict("watch", evidence=["change"])
        with patch("stockpilot.analysis.monotonic", side_effect=[0, 0, 0, 0, 0, 0, 60]):
            self.assertEqual(self.analyze().reason_code, "time_limit")
        self.model.evaluate.assert_called_once()
