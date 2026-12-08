"""Financial disclosures and comparisons of like-for-like company guidance."""

from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True)
class Forecast:
    fiscal_start: date
    fiscal_end: date
    scope: str
    metric: str
    amount: Decimal

    @property
    def comparison_key(self) -> tuple[date, date, str, str]:
        return self.fiscal_start, self.fiscal_end, self.scope, self.metric


@dataclass(frozen=True)
class ProfitForecast:
    """One company forecast of a fiscal year's profits, as disclosed in a financial summary (yen)."""

    code: str
    disclosed_on: date
    order: tuple  # (date, time, disclosure number): later disclosures sort last
    fiscal_end: date
    ordinary_profit: Decimal | None
    operating_profit: Decimal | None
    net_income: Decimal | None


@dataclass(frozen=True)
class Disclosure:
    number: str
    published_at: datetime
    document_type: str
    period_start: date | None
    period_end: date | None
    actual_sales: Decimal | None
    actual_operating_profit: Decimal | None
    actual_net_income: Decimal | None
    forecasts: tuple[Forecast, ...]
    period_type: str | None = None
    fiscal_start: date | None = None
    fiscal_end: date | None = None
    eps: Decimal | None = None
    bps: Decimal | None = None
    owners_equity: Decimal | None = None
    total_assets: Decimal | None = None
    equity_ratio: Decimal | None = None
    shares_issued: Decimal | None = None
    treasury_shares: Decimal | None = None
    # Declared per-share dividends by record period: 1Q, 2Q, 3Q, FY.
    dividends: tuple[tuple[str, Decimal], ...] = ()


def recent_disclosures(
    disclosures: list[Disclosure], trade_date: date, cutoff: datetime, since: date,
) -> list[dict]:
    available = sorted(
        (row for row in disclosures
         if row.published_at.date() <= trade_date and row.published_at <= cutoff),
        key=lambda row: row.published_at,
    )
    reports = []
    for current in available:
        if current.published_at.date() < since:
            continue
        comparisons = []
        for forecast in current.forecasts:
            prior = [
                (row.published_at, row.number, value.amount)
                for row in available if row.published_at < current.published_at
                for value in row.forecasts if value.comparison_key == forecast.comparison_key
            ]
            last_time = max((row[0] for row in prior), default=None)
            latest = [(number, amount) for when, number, amount in prior if when == last_time]
            distinct = {amount for _, amount in latest}
            previous = latest[0][1] if len(distinct) == 1 else None
            change = None if previous is None else forecast.amount - previous
            comparisons.append({
                "forecast": asdict(forecast),
                "previous_amount": previous,
                "previous_disclosure_numbers": [number for number, _ in latest],
                "previous_published_at": last_time,
                "change": change,
                "direction": (
                    "unavailable" if change is None else
                    "raised" if change > 0 else "lowered" if change < 0 else "unchanged"
                ),
            })
        reports.append({"disclosure": asdict(current), "comparisons": comparisons})
    return reports
