"""Market screening and watchlist rules."""

from collections.abc import Mapping, Set
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from .market import JAPAN, DailyBar, Issue, Metrics, ScreeningRules, measure


class WatchAction(StrEnum):
    ADD = "add"
    KEEP = "keep"
    REMOVE = "remove"
    HOLD = "hold"


@dataclass(frozen=True)
class WatchDecision:
    code: str
    name: str | None
    action: WatchAction
    reason: str
    metrics: Metrics | None = None


@dataclass(frozen=True)
class ScreenResult:
    trade_date: date
    previous_trade_date: date | None
    status: str
    new_candidates: tuple[WatchDecision, ...] = ()
    existing_watchlist: tuple[WatchDecision, ...] = ()
    unevaluated_count: int = 0


def review_existing(
    code: str, issue: Issue | None, metrics: Metrics | None, *, rules: ScreeningRules = JAPAN.rules
) -> WatchDecision:
    if issue is None:
        return WatchDecision(code, None, WatchAction.HOLD, "missing_issue")
    if not issue.in_scope:
        return WatchDecision(code, issue.name, WatchAction.REMOVE, "outside_market_scope")
    if metrics is None:
        return WatchDecision(code, issue.name, WatchAction.HOLD, "missing_price_data")
    if (
        abs(metrics.change_percent) < rules.keep_change_percent
        or metrics.turnover < rules.keep_turnover
    ):
        return WatchDecision(code, issue.name, WatchAction.REMOVE, "below_keep_threshold", metrics)
    return WatchDecision(code, issue.name, WatchAction.KEEP, "meets_keep_threshold", metrics)


def screen(
    trade_date: date,
    previous_trade_date: date,
    issues: Mapping[str, Issue],
    current_bars: Mapping[str, DailyBar],
    previous_bars: Mapping[str, DailyBar],
    watchlist: Set[str],
    *, rules: ScreeningRules = JAPAN.rules,
) -> ScreenResult:
    scoped_codes = {code for code, issue in issues.items() if issue.in_scope}
    metrics = {}
    for code in scoped_codes:
        measured = measure(current_bars.get(code), previous_bars.get(code))
        if measured is not None:
            metrics[code] = measured

    if not metrics:
        return ScreenResult(
            trade_date, previous_trade_date, "insufficient_data",
            unevaluated_count=len(scoped_codes),
        )

    qualifying = [
        code for code, values in metrics.items()
        if code not in watchlist
        and abs(values.change_percent) >= rules.add_change_percent
        and values.turnover >= rules.add_turnover
    ]
    qualifying.sort(key=lambda code: (
        -abs(metrics[code].change_percent), -metrics[code].turnover, code
    ))
    additions = tuple(
        WatchDecision(code, issues[code].name, WatchAction.ADD, "meets_add_threshold", metrics[code])
        for code in qualifying[:rules.max_candidates]
    )
    existing = tuple(
        review_existing(code, issues.get(code), metrics.get(code), rules=rules)
        for code in sorted(watchlist)
    )
    return ScreenResult(
        trade_date, previous_trade_date, "completed", additions, existing,
        len(scoped_codes) - len(metrics),
    )
