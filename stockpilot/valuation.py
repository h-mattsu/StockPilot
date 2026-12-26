"""Point-in-time valuation, guidance progress and event estimates from financial summaries.

Every function receives only disclosures published by the decision time. Per-share values are
withheld when a stock split may have occurred after the source disclosure, because a summary
can state per-share figures on either side of the split.
"""

from datetime import date, timedelta
from decimal import Decimal

from .fundamentals import Disclosure

STATEMENT = "FinancialStatements"
QUARTERS = {"1Q": 1, "2Q": 2, "3Q": 3, "FY": 4}
NEXT_PERIOD = {"1Q": "2Q", "2Q": "3Q", "3Q": "FY", "FY": "1Q"}
SETTLEMENT_LAG = 2  # Japanese equities settle T+2.
STANDARD_DISCLOSURE_DAYS = 45  # TSE asks for results within 45 days of the period end.
PROGRESS_METRICS = (("sales", "actual_sales"), ("operating_profit", "actual_operating_profit"),
                    ("net_income", "actual_net_income"))


def available(disclosures: list[Disclosure], cutoff) -> list[Disclosure]:
    return sorted((row for row in disclosures if row.published_at <= cutoff),
                  key=lambda row: (row.published_at, row.number))


def statements(rows: list[Disclosure]) -> list[Disclosure]:
    return [row for row in rows if STATEMENT in row.document_type and row.period_type in QUARTERS
            and row.fiscal_start and row.fiscal_end]


def add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    for last in (31, 30, 29, 28):
        try:
            return date(year, month, min(day.day, last))
        except ValueError:
            continue
    raise ValueError("Invalid date")


def period_end(fiscal_start: date, period_type: str) -> date:
    return add_months(fiscal_start, 3 * QUARTERS[period_type]) - timedelta(days=1)


def previous_weekday(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def nearest_weekday(day: date) -> date:
    return {5: day - timedelta(days=1), 6: day + timedelta(days=1)}.get(day.weekday(), day)


def weekdays_between(start: date, end: date) -> int:
    """Weekdays in (start, end]. Exchange holidays are not removed."""
    if end < start:
        return -weekdays_between(end, start)
    return sum((start + timedelta(days=n)).weekday() < 5 for n in range(1, (end - start).days + 1))


def ex_date_from_sessions(record_date: date, sessions: list[date]) -> date | None:
    """The first session on which a buyer no longer receives the dividend."""
    settled = [day for day in sessions if day <= record_date]
    if (not sessions or sessions[-1] < record_date or len(settled) < SETTLEMENT_LAG
            or settled[-1] < record_date - timedelta(days=7)):
        return None
    return settled[-2]


def estimated_ex_date(record_date: date) -> date:
    """Weekday-only estimate of the ex-dividend date; holidays may move it earlier."""
    settle = record_date
    while settle.weekday() >= 5:
        settle -= timedelta(days=1)
    return previous_weekday(settle)


def split_since(factors, after: date, until: date) -> bool | None:
    """True if a split or consolidation took effect in (after, until]. None if not covered."""
    if not factors or min(factors) > after:
        return None
    return any(after < day <= until and factor != 1 for day, factor in factors.items())


def forecast_for_year(rows, metric, fiscal_start, fiscal_end, scope=None):
    """Latest published forecast for one fiscal year, preferring consolidated figures."""
    preference = {"consolidated": 0, "company": 0, "nonconsolidated": 1}
    found = None
    for row in rows:
        for forecast in row.forecasts:
            if (forecast.metric != metric or forecast.fiscal_start != fiscal_start
                    or forecast.fiscal_end != fiscal_end or (scope and forecast.scope != scope)):
                continue
            key = (row.published_at, -preference.get(forecast.scope, 2))
            if found is None or key > found[0]:
                found = (key, forecast, row)
    return None if found is None else found[1:]


def current_forecast(rows, metric, on_date):
    """Forecast for the fiscal year containing on_date, else the last year before its results."""
    years = {(f.fiscal_start, f.fiscal_end) for row in rows for f in row.forecasts if f.metric == metric}
    current = [year for year in years if year[0] <= on_date <= year[1]]
    if current:
        year, basis = current[0], "current_fiscal_year"
    else:
        past = [year for year in years if year[1] < on_date]
        if not past:
            return None
        year, basis = max(past, key=lambda y: y[1]), "latest_fiscal_year_before_results"
    found = forecast_for_year(rows, metric, *year)
    if found is None:
        return None
    forecast, row = found
    return dict(value=forecast.amount, fiscal_start=forecast.fiscal_start, fiscal_end=forecast.fiscal_end,
                scope=forecast.scope, disclosure=row.number, published_at=row.published_at, basis=basis)


def _ratio(numerator, denominator, scale=Decimal(1), places="0.01"):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return (scale * numerator / denominator).quantize(Decimal(places))


def valuation(rows, close, on_date, factors):
    """Forward P/E, P/B, forward dividend yield and market value at the given close."""
    missing = []
    result = dict(close_yen=close)

    def usable(source, label):
        published = source["published_at"].date()
        split = split_since(factors, published, on_date)
        if split is None:
            missing.append(f"{label}: 開示後の株式分割の有無を日足で確認できません")
        elif split:
            missing.append(f"{label}: 開示後に株式分割・併合があり1株当たり値の基準を確認できません")
        return split is False

    if close is None or close <= 0:
        return dict(result, missing=["終値なし"])
    eps = current_forecast(rows, "eps", on_date)
    result["forecast_eps"] = eps
    result["forward_per"] = None
    if eps is None:
        missing.append("forward_per: 会社予想EPSなし")
    elif usable(eps, "forward_per"):
        if eps["value"] <= 0:
            missing.append("forward_per: 会社予想EPSが0以下")
        else:
            result["forward_per"] = _ratio(close, eps["value"])

    dps = current_forecast(rows, "dividend_ann", on_date)
    result["forecast_dividend"] = dps
    result["forward_dividend_yield_pct"] = None
    if dps is None:
        missing.append("forward_dividend_yield_pct: 年間配当予想なし")
    elif usable(dps, "forward_dividend_yield_pct"):
        result["forward_dividend_yield_pct"] = _ratio(dps["value"], close, Decimal(100), "0.001")

    reports = statements(rows)
    latest = max(reports, key=lambda r: (r.fiscal_end, QUARTERS[r.period_type], r.published_at),
                 default=None)
    result.update(book=None, pbr=None, market_value_yen=None, shares_outstanding=None)
    if latest is None:
        missing.append("pbr: 決算短信なし")
        return dict(result, missing=missing)
    shares = None
    if latest.shares_issued:
        shares = latest.shares_issued - (latest.treasury_shares or 0)
    equity = latest.owners_equity
    if equity is None and latest.total_assets and latest.equity_ratio:
        equity = latest.total_assets * latest.equity_ratio
    bps, basis = latest.bps, "reported_bps"
    if bps is None and equity is not None and shares:
        bps, basis = (equity / shares).quantize(Decimal("0.01")), "owners_equity_per_share"
    source = dict(disclosure=latest.number, published_at=latest.published_at,
                  period_type=latest.period_type, period_end=latest.period_end)
    if usable(source, "pbr・market_value"):
        result["book"] = dict(source, bps=bps, basis=basis if bps is not None else None)
        result["pbr"] = _ratio(close, bps)
        if bps is None:
            missing.append("pbr: BPS・自己資本・株式数なし")
        if shares:
            result["shares_outstanding"] = shares
            result["market_value_yen"] = (close * shares).quantize(Decimal(1))
        else:
            missing.append("market_value_yen: 発行済株式数なし")
    return dict(result, missing=missing)


def progress(rows):
    """Year-to-date results against the latest full-year guidance, versus the prior year."""
    reports = statements(rows)
    if not reports:
        return dict(status="unavailable", missing=["決算短信なし"])
    latest = max(reports, key=lambda r: (r.fiscal_end, QUARTERS[r.period_type], r.published_at))
    head = dict(disclosure=latest.number, published_at=latest.published_at,
                period_type=latest.period_type, fiscal_end=latest.fiscal_end)
    if latest.period_type == "FY":
        return dict(head, status="full_year_reported", metrics={}, missing=[])
    scope = "nonconsolidated" if "_NonConsolidated_" in latest.document_type else "consolidated"
    prior_end = latest.fiscal_start - timedelta(days=1)

    def prior(period_type):
        found = [r for r in reports if r.period_type == period_type and r.fiscal_end == prior_end]
        return max(found, key=lambda r: r.published_at) if found else None

    prior_quarter, prior_year = prior(latest.period_type), prior("FY")
    metrics, missing = {}, []
    for metric, field in PROGRESS_METRICS:
        actual = getattr(latest, field)
        found = forecast_for_year(rows, metric, latest.fiscal_start, latest.fiscal_end, scope)
        forecast, source = found if found else (None, None)
        amount = forecast.amount if forecast else None
        value = _ratio(actual, amount, Decimal(100), "0.1")
        if value is None:
            missing.append(f"{metric}: 実績または正の通期予想なし")
        baseline = None
        if prior_quarter and prior_year:
            baseline = _ratio(getattr(prior_quarter, field), getattr(prior_year, field), Decimal(100), "0.1")
        metrics[metric] = dict(actual=actual, full_year_forecast=amount,
                               forecast_disclosure=source.number if source else None,
                               progress_pct=value, prior_year_progress_pct=baseline,
                               difference_pp=value - baseline if value is not None and baseline is not None
                               else None)
    if not (prior_quarter and prior_year):
        missing.append("前年同期の進捗率: 前年の同じ四半期または通期の決算短信なし")
    return dict(head, status="in_progress", standard_pace_pct=25 * QUARTERS[latest.period_type],
                metrics=metrics, missing=missing)


def next_earnings(rows, on_date):
    """Estimate the next results date from the same quarter a year earlier."""
    reports = statements(rows)
    if not reports:
        return dict(estimated_date=None, missing=["決算短信なし"])
    latest = max(reports, key=lambda r: (r.fiscal_end, QUARTERS[r.period_type], r.published_at))
    upcoming = NEXT_PERIOD[latest.period_type]
    fiscal_start = latest.fiscal_end + timedelta(days=1) if upcoming == "1Q" else latest.fiscal_start
    end = period_end(fiscal_start, upcoming)
    history = [r for r in reports if r.period_type == upcoming]
    missing = []
    if history:
        # The first release of the latest such period: a corrected statement filed months later is not the results date.
        period = max(r.fiscal_end for r in history)
        base = min(r.published_at for r in history if r.fiscal_end == period).date()
        years = max(1, end.year - base.year)
        estimate = add_months(base, 12 * years)
        while estimate <= latest.published_at.date():
            years += 1
            estimate = add_months(base, 12 * years)
        # Shifting a year moves the weekday. Results come out on business days.
        estimate = nearest_weekday(estimate)
        basis = "same_quarter_previous_year"
        reference = base
    else:
        estimate, basis, reference = end + timedelta(days=STANDARD_DISCLOSURE_DAYS), "period_end_plus_45_days", None
        missing.append("前年同期の発表日なし。期末から45日後で代用")
    return dict(last_results=dict(disclosure=latest.number, period_type=latest.period_type,
                                  published_at=latest.published_at),
                next_period_type=upcoming, next_period_end=end, estimated_date=estimate,
                basis=basis, reference_date=reference, overdue=estimate <= on_date,
                weekdays_until=weekdays_between(on_date, estimate), missing=missing)


def ex_date_for(record_date: date, sessions=None):
    """Ex-date from the exchange calendar when it covers the record date, else the weekday estimate.

    The calendar is published ahead of time, so using its future sessions does not look ahead. Year-end
    closures (12/31) and holidays move the ex-date earlier than the weekday estimate."""
    if sessions:
        exact = ex_date_from_sessions(record_date, sessions)
        if exact is not None:
            return exact, "exchange_calendar"
    return estimated_ex_date(record_date), "weekday_estimate"


def next_dividend(rows, on_date, factors, sessions=None):
    """Nearest record date with a positive dividend forecast after on_date's ex-date.

    ``sessions`` (sorted trading days, optional) makes the ex-date exact where it covers the record date."""
    years = sorted({(f.fiscal_start, f.fiscal_end) for row in rows for f in row.forecasts
                    if f.metric.startswith("dividend_") and f.fiscal_end >= on_date})
    for fiscal_start, fiscal_end in years:
        for label in ("1Q", "2Q", "3Q", "FY"):
            record = fiscal_end if label == "FY" else period_end(fiscal_start, label)
            ex_date, basis = ex_date_for(record, sessions)
            if ex_date <= on_date:
                continue
            found = forecast_for_year(rows, f"dividend_{label.lower()}", fiscal_start, fiscal_end)
            if not found or found[0].amount <= 0:
                continue
            forecast, source = found
            split = split_since(factors, source.published_at.date(), on_date)
            return dict(record_date=record, estimated_ex_date=ex_date, period=label,
                        dividend_per_share_forecast=forecast.amount, disclosure=source.number,
                        published_at=source.published_at, basis=basis,
                        split_since_forecast=split, weekdays_until_ex=weekdays_between(on_date, ex_date),
                        **({"sessions_until_ex": sum(on_date < day <= ex_date for day in sessions)}
                           if basis == "exchange_calendar" else {}),
                        missing=[] if split is False else ["予想後の株式分割の有無を確認できない、または分割あり"])
    return dict(estimated_ex_date=None, missing=["権利落ち予定の配当予想なし"])


def snapshot(disclosures, cutoff, close, on_date, factors, sessions=None):
    rows = available(disclosures, cutoff)
    return dict(valuation=valuation(rows, close, on_date, factors), progress=progress(rows),
                earnings=next_earnings(rows, on_date),
                dividend=next_dividend(rows, on_date, factors, sessions))


def dividend_schedule(disclosures, sessions):
    """Declared per-share dividends keyed by actual ex-date, for scoring after the fact.

    Uses the latest published declaration of each record period. Forecasts fill periods whose
    results were not yet published, and are listed separately.
    """
    declared, forecast = {}, {}
    for row in sorted(disclosures, key=lambda r: (r.published_at, r.number)):
        if row.fiscal_start and row.fiscal_end:
            for label, amount in row.dividends:
                declared[(row.fiscal_start, row.fiscal_end, label)] = amount
        for item in row.forecasts:
            if item.metric.startswith("dividend_") and item.metric != "dividend_ann":
                label = item.metric.removeprefix("dividend_").upper()
                forecast[(item.fiscal_start, item.fiscal_end, label)] = item.amount
    events, estimated = {}, []
    for key in sorted(declared.keys() | forecast.keys()):
        fiscal_start, fiscal_end, label = key
        amount = declared.get(key, forecast.get(key))
        if not amount or amount <= 0:
            continue
        record = fiscal_end if label == "FY" else period_end(fiscal_start, label)
        ex_date = ex_date_from_sessions(record, sessions)
        if ex_date is None:
            continue
        events[ex_date] = events.get(ex_date, Decimal(0)) + amount
        if key not in declared:
            estimated.append(str(ex_date))
    return events, estimated
