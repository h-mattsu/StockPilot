"""Analyze a single issue using dated market evidence."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Protocol

from .market import (
    CALENDAR_LOOKBACK_DAYS, JAPAN, DailyBar, Market, MarketDataError, TradingCalendar,
    measure, previous_session,
)

LOOKBACKS = (30, 90)
MAX_ADDITIONAL_FETCHES = 2
ANALYSIS_TIMEOUT = 60.0


@dataclass(frozen=True)
class Fact:
    id: str
    label: str
    from_date: date
    to_date: date
    value: Decimal
    unit: str


@dataclass(frozen=True)
class DataRequest:
    lookback_days: int
    reason: str
    from_date: date
    to_date: date


@dataclass(frozen=True)
class AnalysisResult:
    code: str
    trade_date: date
    status: str
    reason_code: str
    reason: str
    evidence: tuple[Fact, ...] = ()
    counter_evidence: tuple[Fact, ...] = ()
    data_requests: tuple[DataRequest, ...] = ()


class ModelError(RuntimeError):
    """A model response could not be fetched or read."""


class PriceHistorySource(TradingCalendar, Protocol):
    def history(
        self, code: str, start: date, end: date, *, timeout: float
    ) -> Mapping[date, DailyBar]: ...


class StockAnalyzer(Protocol):
    def evaluate(
        self, code: str, trade_date: date, question: str, facts: tuple[Fact, ...],
        *, timeout: float
    ) -> object: ...


def _history_facts(
    bars: Mapping[date, DailyBar], start: date, end: date, days: int, currency: str
) -> tuple[Fact, ...]:
    turnover = [
        bar.turnover for day, bar in bars.items()
        if start <= day <= end and bar.turnover is not None and bar.turnover > 0
    ]
    if not turnover:
        return ()
    return (
        Fact(f"sessions_{days}d", f"売買代金を取得できた取引日数（過去{days}暦日）",
             start, end, Decimal(len(turnover)), "days"),
        Fact(f"average_turnover_{days}d", f"売買代金の平均（過去{days}暦日）",
             start, end, sum(turnover) / len(turnover), currency),
    )


def _validate(
    response: object, facts: Mapping[str, Fact]
) -> tuple[str, str, int | None, tuple[Fact, ...], tuple[Fact, ...]]:
    keys = {"decision", "reason", "evidence_ids", "counter_evidence_ids", "lookback_days"}
    if not isinstance(response, dict) or response.keys() != keys:
        raise ValueError("分析結果の形式が不正です。")
    decision = response["decision"]
    reason = response["reason"]
    lookback = response["lookback_days"]
    if decision not in ("watch", "outside", "hold", "request_history"):
        raise ValueError("分析結果の判定が不正です。")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise ValueError("分析結果の理由が空か、長さの上限を超えています。")

    citations = []
    for key in ("evidence_ids", "counter_evidence_ids"):
        ids = response[key]
        if not isinstance(ids, list) or any(
            not isinstance(item, str) or item not in facts for item in ids
        ):
            raise ValueError("取得済みデータにない根拠が参照されました。")
        citations.append(tuple(facts[item] for item in dict.fromkeys(ids)))

    evidence, counter = citations
    if decision == "request_history":
        if type(lookback) is not int or lookback not in LOOKBACKS:
            raise ValueError("追加取得は同一銘柄の過去30日または90日の日足に限ります。")
    elif lookback is not None or (decision != "hold" and not evidence):
        raise ValueError("確定評価には参照できる根拠が必要です。")
    return decision, reason.strip(), lookback, evidence, counter


def analyze_stock(
    source: PriceHistorySource,
    analyzer: StockAnalyzer,
    code: str,
    trade_date: date,
    now: datetime,
    question: str,
    *,
    market: Market = JAPAN,
    timeout: float = ANALYSIS_TIMEOUT,
    max_fetches: int = MAX_ADDITIONAL_FETCHES,
) -> AnalysisResult:
    deadline = monotonic() + timeout
    requests: list[DataRequest] = []

    def remaining() -> float:
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    def on_hold(reason_code: str, reason: str) -> AnalysisResult:
        return AnalysisResult(code, trade_date, "hold", reason_code, reason,
                              data_requests=tuple(requests))

    def fetch(start: date, end: date) -> dict[date, DailyBar]:
        result = dict(source.history(code, start, end, timeout=remaining()))
        remaining()
        if any(not start <= day <= end for day in result):
            raise MarketDataError("取得期間外の日足が返されました。")
        return result

    if trade_date.toordinal() <= max(LOOKBACKS):
        return on_hold("invalid_date", "日足を比較する期間を確保できません。")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must include a time zone")
    available = market.available_from(trade_date)
    if now < available:
        return on_hold("not_ready", f"指定取引日の取得開始時刻（{available:%H:%M %Z}）を過ぎていません。")

    try:
        calendar_start = trade_date - timedelta(days=CALENDAR_LOOKBACK_DAYS)
        calendar = source.calendar(calendar_start, trade_date, timeout=remaining())
        remaining()
        previous_date = previous_session(calendar, trade_date)
        if previous_date is None:
            return on_hold("market_closed", "指定日は休場日です。")

        earliest = previous_date
        bars = fetch(earliest, trade_date)
        current = bars.get(trade_date)
        metrics = measure(current, bars.get(previous_date))
        if metrics is None or current is None or current.close is None:
            return on_hold("base_data_unavailable", "当日または比較対象の日足に必要な値がありません。")
        facts = {
            fact.id: fact for fact in (
                Fact("close", "終値", trade_date, trade_date, current.close, market.currency),
                Fact("change", "調整後の前営業日比", previous_date, trade_date,
                     metrics.change_percent, "percent"),
                Fact("turnover", "当日の売買代金", trade_date, trade_date,
                     metrics.turnover, market.currency),
            )
        }

        while True:
            response = analyzer.evaluate(
                code, trade_date, question, tuple(facts.values()), timeout=remaining()
            )
            remaining()
            try:
                decision, reason, days, evidence, counter = _validate(response, facts)
            except ValueError as error:
                return on_hold("invalid_model_response", str(error))

            if decision != "request_history":
                reason_code = "model_hold" if decision == "hold" else "evaluated"
                return AnalysisResult(code, trade_date, decision, reason_code, reason,
                                      evidence, counter, tuple(requests))
            if len(requests) >= max_fetches:
                return on_hold("fetch_limit", "追加取得の回数上限に達しました。")

            start = trade_date - timedelta(days=days)
            end = earliest - timedelta(days=1)
            if start > end:
                return on_hold("history_already_checked", "依頼された期間は取得済みです。")

            requests.append(DataRequest(days, reason, start, end))
            additional = fetch(start, end)
            if not any(bar.turnover is not None and bar.turnover > 0
                       for bar in additional.values()):
                return on_hold("no_new_evidence", "追加期間で有効な売買代金を取得できませんでした。")
            bars.update(additional)
            earliest = start
            history = _history_facts(bars, start, trade_date - timedelta(days=1), days, market.currency)
            facts.update((fact.id, fact) for fact in history)
    except TimeoutError:
        return on_hold("time_limit", "分析の時間上限に達しました。")
    except MarketDataError as error:
        return on_hold("market_data_error", str(error))
    except ModelError as error:
        return on_hold("model_error", str(error))
