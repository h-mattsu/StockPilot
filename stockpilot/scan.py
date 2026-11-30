"""Run screening for a target trading date."""

from collections.abc import Mapping, Set
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol

from .market import (
    CALENDAR_LOOKBACK_DAYS, JAPAN, DailyBar, Issue, Market, MarketDataError,
    TradingCalendar, previous_session,
)
from .screening import ScreenResult, screen


class MarketDataSource(TradingCalendar, Protocol):
    def issues(self, trade_date: date) -> Mapping[str, Issue]: ...

    def daily_bars(self, trade_date: date) -> Mapping[str, DailyBar]: ...


@dataclass(frozen=True)
class ScanSnapshot:
    result: ScreenResult
    calendar: Mapping[date, bool]
    issues: Mapping[str, Issue]
    today: Mapping[str, DailyBar]
    previous: Mapping[str, DailyBar]


def run_scan(
    source: MarketDataSource, trade_date: date, now: datetime, watchlist: Set[str],
    *, market: Market = JAPAN,
) -> ScreenResult:
    result = scan_market(source, trade_date, now, watchlist, market=market)
    return result.result if isinstance(result, ScanSnapshot) else result


def scan_market(
    source: MarketDataSource, trade_date: date, now: datetime, watchlist: Set[str],
    *, market: Market = JAPAN, calendar_days: int = CALENDAR_LOOKBACK_DAYS,
) -> ScreenResult | ScanSnapshot:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must include a time zone")
    local_now = now.astimezone(market.timezone)
    if trade_date > local_now.date():
        return ScreenResult(trade_date, None, "not_ready")

    if trade_date.toordinal() <= calendar_days:
        raise MarketDataError("The target date is too early to check the trading calendar")
    calendar_start = trade_date - timedelta(days=calendar_days)
    calendar = source.calendar(calendar_start, trade_date)
    if trade_date not in calendar:
        raise MarketDataError("Trading calendar is missing the target date")
    if not calendar[trade_date]:
        return ScreenResult(trade_date, None, "market_closed")
    if local_now < market.available_from(trade_date):
        return ScreenResult(trade_date, None, "not_ready")

    previous = previous_session(calendar, trade_date)

    today_bars = source.daily_bars(trade_date)
    if not today_bars:
        return ScreenResult(trade_date, previous, "not_ready")

    issues = source.issues(trade_date)
    previous_bars = source.daily_bars(previous)
    if not issues or not previous_bars:
        raise MarketDataError("Issue master or previous trading day's prices are empty")
    result = screen(trade_date, previous, issues, today_bars, previous_bars, watchlist, rules=market.rules)
    return ScanSnapshot(result, calendar, issues, today_bars, previous_bars)
