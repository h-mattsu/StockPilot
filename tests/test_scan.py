from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from stockpilot.market import JAPAN, DailyBar, Issue
from stockpilot.scan import run_scan
from stockpilot.screening import WatchAction


class MarketScanTest(TestCase):
    def test_scan_applies_the_supplied_market_rules(self):
        day = date(2026, 8, 4)
        previous = day - timedelta(days=1)
        market = replace(JAPAN, rules=replace(
            JAPAN.rules, add_turnover=Decimal("150"), keep_turnover=Decimal("50"), max_candidates=1
        ))
        source = Mock()
        source.calendar.return_value = {previous: True, day: True}
        source.issues.return_value = {code: Issue(code, True) for code in ("A", "B", "C")}
        prior_bar = DailyBar(Decimal("100"), Decimal("100"), Decimal("1"))
        source.daily_bars.side_effect = [
            {
                "A": DailyBar(Decimal("105"), Decimal("200"), Decimal("1")),
                "B": DailyBar(Decimal("104"), Decimal("200"), Decimal("1")),
                "C": DailyBar(Decimal("102"), Decimal("40"), Decimal("1")),
            },
            dict.fromkeys(("A", "B", "C"), prior_bar),
        ]

        result = run_scan(source, day, market.available_from(day), {"C"}, market=market)

        self.assertEqual(result.status, "completed")
        self.assertEqual([item.code for item in result.new_candidates], ["A"])
        self.assertEqual(result.existing_watchlist[0].action, WatchAction.REMOVE)
