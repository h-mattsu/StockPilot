"""Historical daily market data for research simulations."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .jquants import read_number
from .market import MarketDataError


@dataclass(frozen=True)
class Quote:
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    factor: Decimal


def quotes(source, code, start, end):
    records = {}
    for row in source._rows("/equities/bars/daily", {"code": code, "from": str(start), "to": str(end)}):
        day = date.fromisoformat(row["Date"])
        factor = read_number(row["AdjFactor"])
        if row["Code"] != code or day in records or not start <= day <= end or not factor or factor <= 0:
            raise MarketDataError(f"{code}: invalid daily bar")
        records[day] = Quote(*(read_number(row[k]) for k in ("O", "H", "L", "C")), factor)
    return records


def market_dataset(source, config, end):
    start = date.fromisoformat(config["calibration_start"])
    universe_date = date.fromisoformat(config["as_of_universe"])
    if universe_date > start:
        raise ValueError("Freeze the universe no later than the first calibration day")
    master = source.issues(universe_date)
    absent = set(config["universe"]) - master.keys()
    if absent:
        raise ValueError(f"Not listed on {universe_date}: {sorted(absent)}")
    calendar = source.calendar(start, end)
    if any(date.fromordinal(n) not in calendar for n in range(start.toordinal(), end.toordinal() + 1)):
        raise MarketDataError("Incomplete daily calendar")
    symbols = ({config["benchmark"]} | set(config["universe"])
               | {row["peer"] for row in config["universe"].values() if row.get("peer")})
    sessions = sorted(day for day, trading in calendar.items() if trading and start <= day <= end)
    return sessions, {code: quotes(source, code, start, end) for code in sorted(symbols)}


def disclosure_dataset(source, config):
    """Financial summaries for the universe when the config asks for them."""
    if not (config.get("fundamentals") or config.get("dividends")):
        return None
    return {code: source.disclosures(code) for code in sorted(config["universe"])}


def attach_qualitative(inputs, config):
    from datetime import datetime

    from .supplemental import select_materials

    for daily in inputs.values():
        cutoff = datetime.fromisoformat(daily["as_of"])
        for code, row in daily["symbols"].items():
            manifest = config.get("qualitative", {}).get(code, {"code": code, "items": []})
            items, _ = select_materials(manifest, code, cutoff)
            row["qualitative"] = {item["id"]: item for item in items}
            row["qualitative_missing"] = not items
