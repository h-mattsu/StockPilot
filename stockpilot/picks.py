"""Ledger for outside stock picks (another AI, a magazine, a friend) bought with a small budget.

A record in ``<root>/records/*.json`` freezes, before the next session opens:

- who recommended what, in which order, and what they said;
- Claude's own view and price forecast for each pick and for the benchmark ETF;
- the budget, the per-side cost assumption and the acceptance criteria.

Scoring buys each pick and the benchmark with the same budget at the next session's open, in whole
``lot`` units (fractional-share services trade one share), and compares them at 5–120 sessions and at
the latest close, with and without dividends. Records are never rewritten; git keeps their history.
"""

import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
import json
import os
from pathlib import Path
from statistics import fmean
import sys

from .forward import SESSION_OPEN, VIEWS, read, stable, write
from .history import quotes as daily_quotes
from .market import JAPAN
from .quantitative import HORIZONS, digest, forward_return

D = Decimal
LEDGER_VERSION = "picks-ledger-v1"


def validate(record):
    for key in ("date", "recorded_at", "source", "budget_yen", "fee_bps_per_side", "benchmark", "picks",
                "criteria", "claude"):
        if key not in record:
            raise ValueError(f"{key} がありません")
    day = date.fromisoformat(record["date"])
    recorded = datetime.fromisoformat(record["recorded_at"])
    if recorded.tzinfo is None:
        raise ValueError("recorded_at にはタイムゾーンが必要です")
    if recorded.date() < day:
        raise ValueError("recorded_at が判断日より前です")
    if D(str(record["budget_yen"])) <= 0 or not 0 <= D(str(record["fee_bps_per_side"])) < 10_000:
        raise ValueError("予算または費用が不正です")
    codes = [p["code"] for p in record["picks"]]
    if not codes or len(set(codes)) != len(codes) or record["benchmark"]["code"] in codes:
        raise ValueError("推奨銘柄が空、重複、またはベンチマークと同じです")
    views = record["claude"]["views"]
    if set(views) != set(codes) | {record["benchmark"]["code"]}:
        raise ValueError("Claude の見立ては全推奨銘柄とベンチマーク分が必要です")
    for code, row in views.items():
        if row.get("view") not in VIEWS or not str(row.get("reason", "")).strip():
            raise ValueError(f"{code}: view または reason が不正です")
        if set(map(int, row["forecast_pct"])) != set(HORIZONS):
            raise ValueError(f"{code}: forecast_pct は {HORIZONS} 営業日すべてが必要です")
    for row in record["picks"]:
        if int(row.get("lot", 1)) < 1:
            raise ValueError(f"{row['code']}: lot が不正です")


def load(root):
    folder = Path(root) / "records"
    records = {}
    for path in sorted(folder.glob("*.json")) if folder.exists() else []:
        record = read(path)
        validate(record)
        records[path.stem] = record
    return records


def shares_for(budget, price, fee, lot):
    """Whole lots that the budget buys at ``price`` including the purchase cost."""
    if not price or price <= 0:
        return D(0)
    units = (budget / (price * (1 + fee)) / lot).to_integral_value(ROUND_FLOOR)
    return units * lot


def outcome(sessions, bars, index, horizon, dividends, budget, fee, lot):
    price = forward_return(sessions, bars, index, horizon)
    if price is None:
        return None
    total = forward_return(sessions, bars, index, horizon, dividends)
    entry = bars[sessions[index + 1]].open
    shares = shares_for(budget, entry, fee, lot)
    cost = shares * entry * (1 + fee)
    value = shares * entry * D(str(1 + total)) * (1 - fee)
    net = float((1 + D(str(total))) * (1 - fee) / (1 + fee) - 1)
    return dict(end_date=str(sessions[index + horizon]), price_pct=100 * price, total_pct=100 * total,
                net_pct=100 * net, shares=shares, cost_yen=cost.quantize(D(1)),
                pnl_yen=(value - cost).quantize(D(1)))


def score_record(record, sessions, prices, dividends):
    day = date.fromisoformat(record["date"])
    if day not in sessions:
        raise ValueError(f"{day} は取引日ではありません")
    index = sessions.index(day)
    budget = D(str(record["budget_yen"]))
    fee = D(str(record["fee_bps_per_side"])) / 10_000
    bench = record["benchmark"]["code"]
    lots = {p["code"]: D(str(p.get("lot", 1))) for p in record["picks"]}
    lots[bench] = D(str(record["benchmark"].get("lot", 1)))
    views = record["claude"]["views"]
    entry = sessions[index + 1] if index + 1 < len(sessions) else None
    late = None
    if entry is not None:
        late = datetime.fromisoformat(record["recorded_at"]) >= datetime.combine(entry, SESSION_OPEN, JAPAN.timezone)
    horizons = {}
    for horizon in HORIZONS:
        result = {code: outcome(sessions, prices[code], index, horizon, dividends.get(code, {}), budget, fee,
                                lots[code]) for code in lots}
        if any(v is None for v in result.values()):
            continue
        for code, row in result.items():
            row["forecast_pct"] = views[code]["forecast_pct"][str(horizon)]
            row["forecast_error_pct"] = abs(row["forecast_pct"] - row["price_pct"])
            if code != bench:
                row["excess_net_pct"] = row["net_pct"] - result[bench]["net_pct"]
        horizons[str(horizon)] = result
    latest = None
    elapsed = len(sessions) - 1 - index
    if elapsed >= 1:
        latest = dict(sessions_held=elapsed, results={
            code: outcome(sessions, prices[code], index, elapsed, dividends.get(code, {}), budget, fee, lots[code])
            for code in lots})
        base = latest["results"][bench]
        for code, row in latest["results"].items():
            if code != bench and row and base:
                row["excess_net_pct"] = row["net_pct"] - base["net_pct"]
    return dict(date=record["date"], entry_date=str(entry) if entry else None, recorded_late=late,
                record_sha256=digest(record), horizons=horizons, latest=latest)


def summarize(scored, records):
    """Pooled across records: excess of each pick over the benchmark, by the recommender's rank."""
    summary = {}
    for horizon in map(str, HORIZONS):
        excess, first, errors, zero = [], [], [], []
        for name, item in scored.items():
            if item["recorded_late"] or horizon not in item["horizons"]:
                continue
            result = item["horizons"][horizon]
            picks = sorted(records[name]["picks"], key=lambda p: p["rank"])
            for pick in picks:
                excess.append(result[pick["code"]]["excess_net_pct"])
            first.append(result[picks[0]["code"]]["excess_net_pct"])
            for row in result.values():
                errors.append(row["forecast_error_pct"])
                zero.append(abs(row["price_pct"]))
        if excess:
            summary[horizon] = dict(
                picks=len(excess), mean_excess_net_pct=fmean(excess), beat_benchmark=sum(v > 0 for v in excess),
                top_picks=len(first), mean_top_excess_net_pct=fmean(first),
                claude_mae_pct=fmean(errors), zero_forecast_mae_pct=fmean(zero))
    return summary


def market(source, records, end):
    first = min(date.fromisoformat(r["date"]) for r in records.values())
    calendar = source.calendar(first, end)
    sessions = sorted(d for d, trading in calendar.items() if trading and first <= d <= end)
    codes = sorted({p["code"] for r in records.values() for p in r["picks"]}
                   | {r["benchmark"]["code"] for r in records.values()})
    prices = {code: daily_quotes(source, code, first, end) for code in codes}
    while sessions and any(sessions[-1] not in prices[c] for c in codes):
        sessions.pop()
    return sessions, prices, codes


def payouts(source, codes, sessions, overrides):
    from .backtest import dividend_events

    config = dict(universe={c: {} for c in codes}, benchmark=codes[0], dividend_overrides=overrides)
    disclosures = {c: source.disclosures(c) for c in codes if c not in overrides}
    return dividend_events(sessions, config, disclosures)


def score(source, root, end, overrides=None):
    records = load(root)
    if not records:
        raise ValueError("採点できる記録がありません")
    sessions, prices, codes = market(source, records, end)
    if not sessions:
        raise ValueError("採点できる取引日がありません")
    dividends, basis = payouts(source, codes, sessions, overrides or {})
    scored = {name: score_record(record, sessions, prices, dividends) for name, record in records.items()}
    return stable(dict(ledger_version=LEDGER_VERSION, scored_through=str(sessions[-1]), dividend_basis=basis,
                       summary=summarize(scored, records), records=scored))


def main(argv=None):
    from .jquants import JQuantsMarketData, MarketDataError

    parser = argparse.ArgumentParser(prog="python -m stockpilot.picks", description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("check", "score"))
    parser.add_argument("--root", default="docs/picks")
    parser.add_argument("--dividends", default="docs/forward/dividends.json",
                        help="ETF distributions that J-Quants does not carry")
    parser.add_argument("--date", type=date.fromisoformat, help="Score through this date (default: today JST)")
    args = parser.parse_args(argv)
    try:
        if args.step == "check":
            records = load(args.root)
            print(json.dumps({name: digest(r) for name, r in records.items()}, ensure_ascii=False, indent=1))
            return 0
        api_key = os.environ.get("JQUANTS_API_KEY", "").strip()
        if not api_key:
            parser.error("JQUANTS_API_KEY must be set")
        end = args.date or datetime.now(JAPAN.timezone).date()
        path = Path(args.dividends)
        overrides = read(path) if path.exists() else {}
        report = score(JQuantsMarketData(api_key, retry_rate_limits=True), args.root, end, overrides)
        write(Path(args.root) / "scorecard.json", report)
        print(json.dumps(dict(scored_through=report["scored_through"], summary=report["summary"],
                              latest={n: r["latest"] for n, r in report["records"].items()}),
                         ensure_ascii=False, indent=1, default=str))
        return 0
    except (OSError, ValueError, KeyError, MarketDataError) as err:
        parser.exit(1, f"picks: {err}\n")


if __name__ == "__main__":
    sys.exit(main())
