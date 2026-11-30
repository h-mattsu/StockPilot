"""Build a historical evidence report for candidates from the market scan."""

from collections.abc import Mapping, Set
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from statistics import mean
from typing import Protocol

from .fundamentals import Disclosure, recent_disclosures
from .market import JAPAN, DailyBar, MarketDataError, measure
from .scan import MarketDataSource, ScanSnapshot, scan_market


class ResearchSource(MarketDataSource, Protocol):
    def history(
        self, code: str, start: date, end: date, *, timeout: float
    ) -> Mapping[date, DailyBar]: ...

    def disclosures(self, code: str) -> list[Disclosure]: ...


def _history_metrics(
    sessions: list[date], bars: Mapping[date, DailyBar], trade_date: date,
) -> dict:
    if len(sessions) < 21:
        return {"change_5_sessions_percent": None, "volume_ratio_20_sessions": None}
    close = bars.get(trade_date)
    if close is None:
        return {"change_5_sessions_percent": None, "volume_ratio_20_sessions": None}
    prior = bars.get(sessions[-6])
    factor = Decimal(1)
    for day in sessions[-5:]:
        bar = bars.get(day)
        if bar is None or bar.adjustment_factor is None or bar.adjustment_factor <= 0:
            factor = None
            break
        factor *= bar.adjustment_factor
    change = None
    if factor and prior and prior.close and prior.close > 0 and close.close and close.close > 0:
        change = 100 * (close.close / (prior.close * factor) - 1)

    volumes = []
    volume_factor = Decimal(1)
    for day in reversed(sessions[-21:]):
        bar = bars.get(day)
        if bar is None or bar.volume is None or bar.volume <= 0:
            break
        volumes.append(bar.volume / volume_factor)
        if bar.adjusts_volume:
            if bar.adjustment_factor is None or bar.adjustment_factor <= 0:
                break
            volume_factor *= bar.adjustment_factor
    ratio = volumes[0] / mean(volumes[1:]) if len(volumes) == 21 else None
    return {
        "change_5_sessions_percent": change,
        "volume_ratio_20_sessions": ratio,
        "volume_sample_size": max(0, len(volumes) - 1),
    }


def research_candidates(
    source: ResearchSource, trade_date: date, now: datetime, codes: Set[str],
) -> dict:
    # The overnight batch for trade-date financial summaries is published around 00:30 JST.
    cutoff = datetime.combine(trade_date + timedelta(days=1), time(1), JAPAN.timezone)
    report = {
        "trade_date": trade_date, "cutoff": cutoff, "collection_started_at": now,
        "currency": JAPAN.currency, "status": "not_ready",
        "availability_basis": "scheduled_batch_estimate",
        "candidates": [],
    }
    if now < cutoff:
        return report
    snapshot = scan_market(source, trade_date, now, set(), calendar_days=50)
    if not isinstance(snapshot, ScanSnapshot):
        return {**report, "status": snapshot.status}
    report["status"] = snapshot.result.status
    report["previous_trade_date"] = snapshot.result.previous_trade_date
    candidates = [item for item in snapshot.result.new_candidates if not codes or item.code in codes]
    report["not_selected"] = sorted(codes - {item.code for item in candidates})
    if not candidates:
        return report

    changes = {}
    for code, issue in snapshot.issues.items():
        metrics = measure(snapshot.today.get(code), snapshot.previous.get(code))
        if issue.in_scope and metrics is not None:
            changes[code] = metrics.change_percent
    sessions = sorted(day for day, opened in snapshot.calendar.items() if opened)[-21:]
    history_complete = len(sessions) == 21 and all(
        sessions[0] + timedelta(days=offset) in snapshot.calendar
        for offset in range((trade_date - sessions[0]).days + 1)
    )

    for candidate in candidates:
        code = candidate.code
        sector = snapshot.issues[code].sector
        peers = [value for other, value in changes.items()
                 if other != code and sector and snapshot.issues[other].sector == sector]
        reference = [value for other, value in changes.items() if other != code]
        peer_mean = mean(peers) if peers else None
        market_mean = mean(reference) if reference else None
        errors = {}
        history = {}
        if history_complete:
            try:
                previous = snapshot.result.previous_trade_date
                bars = dict(source.history(code, sessions[0], previous - timedelta(days=1), timeout=120))
                bars[trade_date] = snapshot.today[code]
                bars[previous] = snapshot.previous[code]
                history = _history_metrics(sessions, bars, trade_date)
            except (MarketDataError, TimeoutError) as error:
                errors["history"] = str(error) or "timeout"
        else:
            errors["history"] = "insufficient_calendar"

        disclosures = None
        try:
            disclosures = recent_disclosures(
                source.disclosures(code), trade_date, cutoff, trade_date - timedelta(days=30)
            )
        except (MarketDataError, TimeoutError) as error:
            errors["disclosures"] = str(error) or "timeout"
        report["candidates"].append({
            **asdict(candidate), "sector": sector, "peer_count": len(peers),
            "peer_mean_change_percent": peer_mean,
            "change_vs_peers_points": None if peer_mean is None else changes[code] - peer_mean,
            "market_count": len(reference), "market_mean_change_percent": market_mean,
            "change_vs_market_points": None if market_mean is None else changes[code] - market_mean,
            "history": history, "disclosures": disclosures, "errors": errors,
        })
    if any(item["errors"] for item in report["candidates"]):
        report["status"] = "partial"
    return report
