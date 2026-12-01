"""US market moves known at the Tokyo decision, and those between it and the next open.

The decision is made at 17:00 JST and executed at the next Tokyo open. The US session in between
moves the opening price. FRED is used as the archive of closing values; FRED itself publishes
later, so each value stands for the live quote a trader could see at the market time listed in
SERIES.
"""

import csv
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from io import StringIO
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .market import JAPAN

NEW_YORK = ZoneInfo("America/New_York")
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?"
SERIES = {
    "SP500": ("S&P 500 終値", time(16, 0)),
    "NASDAQCOM": ("NASDAQ総合 終値", time(16, 0)),
    "VIXCLS": ("VIX 終値", time(16, 15)),
    "DEXJPUS": ("ドル円 NY正午レート", time(12, 0)),
}
PREOPEN = time(8, 0)


def read_series(fetch, series, start, end):
    url = FRED_CSV + urlencode({"id": series, "cosd": str(start), "coed": str(end)})
    rows = list(csv.reader(StringIO(fetch(url).decode("utf-8-sig"))))
    if not rows or rows[0] != ["observation_date", series]:
        raise ValueError(f"{series}: FREDのCSV形式を確認できません")
    values = {}
    for row in rows[1:]:
        if len(row) != 2:
            raise ValueError(f"{series}: FREDのCSV形式を確認できません")
        day, value = row
        if value in ("", "."):
            continue  # US holiday or no fixing
        try:
            number = Decimal(value)
        except InvalidOperation as err:
            raise ValueError(f"{series}: 数値でない観測値") from err
        if not number.is_finite() or number <= 0:
            raise ValueError(f"{series}: 不正な観測値")
        values[date.fromisoformat(day)] = number
    return values


def dataset(fetch, start, end):
    return {series: read_series(fetch, series, start, end) for series in SERIES}


def available_at(series, day):
    return datetime.combine(day, SERIES[series][1], NEW_YORK)


def known(values, series, cutoff):
    return sorted((day, value) for day, value in values.items() if available_at(series, day) <= cutoff)


def change_pct(before, after):
    return (100 * (after / before - 1)).quantize(Decimal("0.01"))


def context(data, cutoff):
    """Latest values available at the cutoff, with changes over one and five observations."""
    items, missing = {}, []
    for series, values in data.items():
        observed = known(values, series, cutoff)
        if len(observed) < 6:
            missing.append(f"{series}: 判断時点までの観測値が不足")
            continue
        day, value = observed[-1]
        items[series] = dict(label=SERIES[series][0], date=day, value=value,
                             market_time=available_at(series, day),
                             change_1_obs_pct=change_pct(observed[-2][1], value),
                             change_5_obs_pct=change_pct(observed[-6][1], value))
    return items, missing


def preopen_time(execution_date):
    return datetime.combine(execution_date, PREOPEN, JAPAN.timezone)


def overnight(data, decision_at, execution_date):
    """Moves that became known after the decision and before the execution day's pre-open check."""
    checked = preopen_time(execution_date)
    moves = {}
    for series, values in data.items():
        before, after = known(values, series, decision_at), known(values, series, checked)
        if not before or not after:
            moves[series] = None
            continue
        new = [day for day, _ in after if day > before[-1][0]]
        moves[series] = dict(observations=len(new), from_date=before[-1][0], to_date=after[-1][0],
                             value=after[-1][1], change_pct=change_pct(before[-1][1], after[-1][1]))
    return dict(checked_at=checked, moves=moves)


def guard(moves, rule):
    """Reasons to cancel new purchases at the next open, or an empty list."""
    reasons = []
    sp500, vix = moves["moves"].get("SP500"), moves["moves"].get("VIXCLS")
    if "sp500_drop_pct" in rule and sp500 and sp500["change_pct"] <= -Decimal(str(rule["sp500_drop_pct"])):
        reasons.append(f"前夜のS&P500が{sp500['change_pct']}%")
    if "vix_above" in rule and vix and vix["observations"] and vix["value"] > Decimal(str(rule["vix_above"])):
        reasons.append(f"前夜のVIXが{vix['value']}")
    return reasons
