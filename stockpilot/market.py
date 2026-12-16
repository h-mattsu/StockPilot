"""Exchange settings and the market data used by StockPilot."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

CALENDAR_LOOKBACK_DAYS = 14


@dataclass(frozen=True)
class ScreeningRules:
    add_change_percent: Decimal
    add_turnover: Decimal
    keep_change_percent: Decimal
    keep_turnover: Decimal
    max_candidates: int


@dataclass(frozen=True)
class Market:
    timezone: ZoneInfo
    currency: str
    daily_data_time: time
    rules: ScreeningRules

    def available_from(self, trade_date: date) -> datetime:
        return datetime.combine(trade_date, self.daily_data_time, tzinfo=self.timezone)


JAPAN = Market(
    timezone=ZoneInfo("Asia/Tokyo"),
    currency="JPY",
    daily_data_time=time(17),
    rules=ScreeningRules(
        add_change_percent=Decimal("3"),
        add_turnover=Decimal("100000000"),
        keep_change_percent=Decimal("1"),
        keep_turnover=Decimal("50000000"),
        max_candidates=10,
    ),
)


@dataclass(frozen=True)
class Issue:
    name: str
    in_scope: bool  # TSE Prime common stock: the default screen and scan universe
    sector: str | None = None
    market: str | None = None  # J-Quants market code (0111 Prime, 0112 Standard, 0113 Growth)
    common_stock: bool = False


@dataclass(frozen=True)
class DailyBar:
    """Price and turnover in the market's quoted currency on the trading day."""

    close: Decimal | None
    turnover: Decimal | None
    adjustment_factor: Decimal | None
    volume: Decimal | None = None
    adjusts_volume: bool = True


@dataclass(frozen=True)
class PriceSnapshot:
    """One session's close, split-adjusted open/close (comparable across dates) and turnover in yen."""

    close: Decimal | None
    adjusted_close: Decimal | None
    turnover: Decimal | None
    adjusted_open: Decimal | None = None
    adjusted_high: Decimal | None = None
    adjusted_low: Decimal | None = None


@dataclass(frozen=True)
class Valuation:
    """J-Quants daily valuation. ``forward_*`` use the company forecast; market cap is in million yen."""

    eps: Decimal | None
    forward_eps: Decimal | None
    per: Decimal | None
    forward_per: Decimal | None
    pbr: Decimal | None
    roe: Decimal | None
    forward_roe: Decimal | None
    market_cap: Decimal | None


@dataclass(frozen=True)
class Metrics:
    change_percent: Decimal
    turnover: Decimal


def measure(current: DailyBar | None, previous: DailyBar | None) -> Metrics | None:
    if current is None or previous is None:
        return None
    close = current.close
    previous_close = previous.close
    factor = current.adjustment_factor
    turnover = current.turnover
    if (
        close is None or close <= 0
        or previous_close is None or previous_close <= 0
        or factor is None or factor <= 0
        or turnover is None or turnover <= 0
    ):
        return None
    comparable_previous_close = previous_close * factor
    change = 100 * (close - comparable_previous_close) / comparable_previous_close
    return Metrics(change, turnover)


class MarketDataError(RuntimeError):
    """Market data could not be fetched or validated."""


class TradingCalendar(Protocol):
    def calendar(
        self, start: date, end: date, *, timeout: float | None = None
    ) -> Mapping[date, bool]: ...


def previous_session(calendar: Mapping[date, bool], trade_date: date) -> date | None:
    if trade_date not in calendar:
        raise MarketDataError("Trading calendar is missing the target date")
    if not calendar[trade_date]:
        return None
    for offset in range(1, CALENDAR_LOOKBACK_DAYS + 1):
        previous = trade_date - timedelta(days=offset)
        if previous not in calendar:
            raise MarketDataError("Trading calendar is missing a date before the target date")
        if calendar[previous]:
            return previous
    raise MarketDataError("Previous trading date was not found in the calendar")
