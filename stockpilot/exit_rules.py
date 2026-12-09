"""Sell rules and one market-regime condition, replayed on the candidate screen's past picks (exit-rules-v1).

The rules, data and adoption criteria are fixed in ``docs/analysis/exit-rules/protocol.md``. Each judgment date
buys its picks at the next open, equal weight, and is valued at the 60th session's close. A rule changes only how a
position leaves: a price stop sells at the next open into cash, the 20-session review switches a laggard into
TOPIX, and the regime condition skips a judgment date whose TOPIX close is at or below its 200-session average.
"""

from datetime import date
import json
import random
from statistics import fmean

HORIZON = 60
REVIEW_AT = 20
SMA = 200
FEE = 0.001  # one way
RULES = ("H", "S20", "S15", "R", "SR", "G")
TESTED = RULES[1:]
YEARS = ("2022", "2023", "2024", "2025", "2026")


def position_value(path, topix, stop=None, review=False):
    """Value of 1 yen put into one pick, and how it left.

    ``path[k]`` and ``topix[k]`` are ``(open, close)`` of session i+k for k = 0..HORIZON (k = 0 is the judgment
    date, not used for a pick), or ``None`` when the issue has no bar. Returns ``(value, exit)`` with exit one of
    ``hold``, ``stop``, ``review``; ``(None, "no_entry")`` or ``(None, "no_exit")`` when the pick cannot be valued.
    """
    if path[1] is None or path[1][0] is None:
        return None, "no_entry"
    entry = path[1][0]
    for k in range(1, HORIZON):
        bar = path[k]
        if bar is None or bar[1] is None:
            continue
        if stop is not None and bar[1] <= entry * (1 - stop):
            sell = next((path[j][0] for j in range(k + 1, HORIZON + 1) if path[j] and path[j][0] is not None), None)
            if sell is None:
                break
            return (1 - FEE) * sell / entry * (1 - FEE), "stop"
        if review and k == REVIEW_AT:
            if bar[1] / entry < topix[REVIEW_AT][1] / topix[1][0]:
                switch = path[k + 1][0] if path[k + 1] and path[k + 1][0] is not None else None
                if switch is not None:
                    held = (1 - FEE) * switch / entry * (1 - FEE)
                    return held * (1 - FEE) * topix[HORIZON][1] / topix[REVIEW_AT + 1][0] * (1 - FEE), "review"
    last = path[HORIZON]
    if last is None or last[1] is None:
        return None, "no_exit"
    return (1 - FEE) * last[1] / entry * (1 - FEE), "hold"


def above_sma(closes):
    """Whether the last close is above the mean of the last ``SMA`` closes (the judgment date included)."""
    if len(closes) < SMA:
        return None
    return closes[-1] > fmean(closes[-SMA:])


def judgment_day(paths, topix, regime_up):
    """Per rule, the day's equal-weight return in percent and the exits, plus the TOPIX return."""
    params = dict(H={}, S20=dict(stop=0.20), S15=dict(stop=0.15), R=dict(review=True),
                  SR=dict(stop=0.20, review=True))
    out, counts = {}, {}
    for rule, kw in params.items():
        values = [position_value(p, topix, **kw) for p in paths]
        priced = [v for v, _ in values if v is not None]
        out[rule] = round(100 * (fmean(priced) - 1), 4) if priced else None
        counts[rule] = {kind: sum(1 for _, k in values if k == kind)
                        for kind in ("hold", "stop", "review", "no_entry", "no_exit")}
    out["G"] = out["H"] if regime_up else 0.0
    bench = (1 - FEE) * topix[HORIZON][1] / topix[1][0] * (1 - FEE)
    hold = [position_value(p, topix)[0] for p in paths]
    deep = sum(1 for v in hold if v is not None and v <= 0.80)
    return out, counts, round(100 * (bench - 1), 4), deep, sum(1 for v in hold if v is not None)


def block_bootstrap(diffs, block=3, reps=10_000, seed=0, q=0.01):
    """Lower ``q`` quantile of the mean of ``diffs`` resampled in blocks of consecutive dates."""
    rng = random.Random(seed)
    n = len(diffs)
    starts = list(range(n - block + 1))
    means = []
    for _ in range(reps):
        sample = []
        while len(sample) < n:
            s = rng.choice(starts)
            sample.extend(diffs[s:s + block])
        means.append(fmean(sample[:n]))
    means.sort()
    return means[int(q * reps)]


def tail(values, share=0.10):
    k = max(1, round(len(values) * share))
    return fmean(sorted(values)[:k])


def summarize(days):
    """Per rule: means, comparisons with H and TOPIX, the worst 10%, years, and the protocol's verdicts."""
    base = [d["returns"]["H"] for d in days]
    summary = {}
    for rule in RULES:
        vals = [d["returns"][rule] for d in days]
        diffs = [v - b for v, b in zip(vals, base)]
        years = {y: round(fmean(x), 3) for y in YEARS
                 if (x := [df for df, d in zip(diffs, days) if d["date"].startswith(y)])}
        row = dict(mean_pct=round(fmean(vals), 3), worst10_mean_pct=round(tail(vals), 3),
                   beat_topix=f"{sum(v > d['topix_pct'] for v, d in zip(vals, days))}/{len(days)}")
        if rule != "H":
            lower = block_bootstrap(diffs)
            row.update(minus_h_mean_pt=round(fmean(diffs), 3), minus_h_lower_1pct=round(lower, 3),
                       vs_h=dict(better=sum(x > 1e-9 for x in diffs), same=sum(abs(x) <= 1e-9 for x in diffs),
                                 worse=sum(x < -1e-9 for x in diffs)),
                       minus_h_by_year=years,
                       worst10_minus_h_pt=round(tail(vals) - tail(base), 3))
            gain = lower > 0 and sum(v > 0 for v in years.values()) >= 3
            guard = row["worst10_minus_h_pt"] >= 1 and row["minus_h_mean_pt"] >= -0.3
            row["adopted"] = dict(return_improvement=gain, loss_control=guard)
            if rule == "G":
                skipped = [d for d in days if not d["regime_up"]]
                row["skipped_dates"] = len(skipped)
                row["skipped_h_mean_pct"] = round(fmean(d["returns"]["H"] for d in skipped), 3) if skipped else None
                if len(skipped) < 5:
                    row["adopted"] = "評価不能（買わなかった判断日が5日未満）"
        summary[rule] = row
    summary["TOPIX"] = dict(mean_pct=round(fmean(d["topix_pct"] for d in days), 3),
                            worst10_mean_pct=round(tail([d["topix_pct"] for d in days]), 3))
    return summary


def run(backtest, sessions, bars, topix):
    """``bars(day)`` returns ``{code: (open, close)}`` adjusted to one basis; ``topix`` maps a date to (open, close)."""
    index = {d: n for n, d in enumerate(sessions)}
    tdays = sorted(topix)
    days = []
    for row in backtest["rows"]:
        day = date.fromisoformat(row["date"])
        i = index[day]
        window = sessions[i:i + HORIZON + 1]
        if len(window) < HORIZON + 1:
            raise ValueError(f"{day}: {HORIZON} 営業日後の日足がキャッシュにありません")
        per_day = [bars(d) for d in window]
        paths = [[per_day[k].get(code) for k in range(HORIZON + 1)] for code in row["picks"]]
        tpath = [topix.get(d) for d in window]
        if any(tpath[k] is None for k in (1, REVIEW_AT, REVIEW_AT + 1, HORIZON)):
            raise ValueError(f"{day}: TOPIX の値が欠けています")
        closes = [topix[d][1] for d in tdays if d <= day]
        regime = above_sma(closes)
        if regime is None:
            raise ValueError(f"{day}: TOPIX の終値が {SMA} 営業日分ありません")
        returns, exits, bench, deep, priced = judgment_day(paths, tpath, regime)
        days.append(dict(date=row["date"], picks=len(row["picks"]), regime_up=regime,
                         topix_close=closes[-1], topix_sma200=round(fmean(closes[-SMA:]), 2),
                         returns=returns, topix_pct=bench, exits=exits, below_minus20_at_60=deep,
                         priced=priced, backtest_v2_60_pct=row["60"]["picks_pct"]))
    return dict(protocol="exit-rules-v1", horizon=HORIZON, fee_one_way=FEE, dates=len(days),
                summary=summarize(days), days=days)


def load_inputs(backtest_path, cache_root, extra_topix=None):
    """Read the frozen backtest and the needed bars from the swing cache, keeping only the picked codes."""
    from . import swing_data

    backtest = json.loads(open(backtest_path, encoding="utf-8").read())
    first = date.fromisoformat(backtest["rows"][0]["date"])
    sessions, bars, _, topix = swing_data.load(cache_root, first=first)
    codes = {c for r in backtest["rows"] for c in r["picks"]}
    last = date.fromisoformat(backtest["rows"][-1]["date"])
    end = sessions[sessions.index(last) + HORIZON]
    kept = {}
    for day, rows in bars():
        if day > end:
            break
        kept[day] = {c: (rows[c][0], rows[c][3]) for c in codes if c in rows and rows[c]}
    topix = {**(extra_topix or {}), **topix}
    return backtest, [d for d in sessions if d <= end], kept.__getitem__, topix


# ---------------------------------------------------------------------------------------------------------------
# exit-rules-v1.1 (docs/analysis/exit-rules/protocol-v1.1.md): every slot is followed to the horizon on the same
# capital, delisted issues continue on their successor, and the benchmark is the buyable ETF with distributions,
# compared with stocks that receive their dividends.

PARAMS = dict(H={}, S20=dict(stop=0.20), S15=dict(stop=0.15), R=dict(review=True), SR=dict(stop=0.20, review=True))


def leg(entry, exit_price, paid):
    """Value of 1 yen bought at ``entry`` (one-way fee) and sold at ``exit_price`` (one-way fee), plus cash paid."""
    return (1 - FEE) / entry * (exit_price * (1 - FEE) + paid)


def slot_value(path, paid, etf, etf_paid, stop=None, review=False):
    """Value of 1 yen given to one pick, and how it ended.

    ``path[k]`` is ``(open, close)`` of session i+k on the adjusted basis or ``None``. ``paid(a, b)`` is the cash
    per share received by a holder bought at session a's open and sold at session b; ``etf``/``etf_paid`` are the
    same for the ETF. A slot without an entry stays in cash; a path that ends before the horizon (a delisting with
    no successor) is sold at its last close.
    """
    if path[1] is None or path[1][0] is None:
        return 1.0, "cash"
    entry = path[1][0]
    last = max((k for k in range(1, HORIZON + 1) if path[k] is not None and path[k][1] is not None), default=None)
    if last is None:
        return 1.0, "cash"
    for k in range(1, min(last, HORIZON - 1) + 1):
        bar = path[k]
        if bar is None or bar[1] is None:
            continue
        if stop is not None and bar[1] <= entry * (1 - stop):
            j = next((j for j in range(k + 1, HORIZON + 1) if path[j] and path[j][0] is not None), None)
            if j is not None:
                return leg(entry, path[j][0], paid(1, j)), "stop"
        if review and k == REVIEW_AT:
            mine = (bar[1] + paid(1, k)) / entry
            market = (etf[REVIEW_AT][1] + etf_paid(1, REVIEW_AT)) / etf[1][0]
            nxt = path[k + 1]
            if mine < market and nxt is not None and nxt[0] is not None:
                held = leg(entry, nxt[0], paid(1, k + 1))
                return held * leg(etf[k + 1][0], etf[HORIZON][1], etf_paid(k + 1, HORIZON)), "review"
    if last < HORIZON:
        return leg(entry, path[last][1], paid(1, last)), "delisted_cash"
    return leg(entry, path[HORIZON][1], paid(1, HORIZON)), "hold"


def judgment_day_v11(paths, paids, etf, etf_paid, regime_up):
    out, exits = {}, {}
    for rule, kw in PARAMS.items():
        values = [slot_value(p, pd, etf, etf_paid, **kw) for p, pd in zip(paths, paids)]
        out[rule] = round(100 * (fmean(v for v, _ in values) - 1), 4)
        exits[rule] = {kind: sum(1 for _, k in values if k == kind)
                       for kind in ("hold", "stop", "review", "cash", "delisted_cash")}
    out["G"] = out["H"] if regime_up else 0.0
    bench = leg(etf[1][0], etf[HORIZON][1], etf_paid(1, HORIZON))
    return out, exits, round(100 * (bench - 1), 4)


def dividend_events_from_cache(rows_by_code, sessions):
    """Per code ``{ex_date: yen per share as declared}`` and the ex-dates that used a forecast."""
    from .jquants import JQuantsMarketData
    from .valuation import dividend_schedule

    events, estimated = {}, {}
    for code, rows in rows_by_code.items():
        disclosures = [JQuantsMarketData.parse_summary(r) for r in rows]
        events[code], estimated[code] = dividend_schedule(disclosures, sessions)
    return events, estimated


def run_v11(backtest, sessions, bars, topix, successors, dividends, etf_events, connect=True):
    """``bars(day)`` gives ``{code: (open, close, raw_close)}``; ``dividends[code]`` is ``{ex_date: yen}``."""
    from . import etf as etfmod

    index = {d: n for n, d in enumerate(sessions)}
    tdays = sorted(topix)
    days, used_forecast = [], 0
    for row in backtest["rows"]:
        day = date.fromisoformat(row["date"])
        i = index[day]
        window = sessions[i:i + HORIZON + 1]
        per_day = [bars(d) for d in window]

        def bar_of(code, k, ratio=1.0):
            b = per_day[k].get(code)
            return None if b is None else (b[0] * ratio if b[0] is not None else None,
                                           b[1] * ratio if b[1] is not None else None)

        def paid_fn(codes):
            # cash per original share for ex-dates in (window[a], window[b]], adjusted to today's price basis
            def paid(a, b):
                total = 0.0
                for code, ratio in codes:
                    for ex, amount in dividends.get(code, {}).items():
                        if window[a] < ex <= window[b]:
                            k = window.index(ex) if ex in window else None
                            cum = per_day[k - 1].get(code) if k else None
                            if cum and cum[2]:
                                total += float(amount) * (cum[1] / cum[2]) * ratio
                return total
            return paid

        paths, paids = [], []
        for code in row["picks"]:
            path = [bar_of(code, k) for k in range(HORIZON + 1)]
            codes = [(code, 1.0)]
            nxt = successors.get(code) if connect else None
            if nxt:
                ratio = float(nxt["ratio"])
                path = [path[k] if path[k] is not None else bar_of(nxt["to"], k, ratio) for k in range(HORIZON + 1)]
                codes.append((nxt["to"], ratio))
            paths.append(path)
            paids.append(paid_fn(codes))
        etf = [bar_of(etfmod.CODE, k) for k in range(HORIZON + 1)]
        if any(etf[k] is None for k in (1, REVIEW_AT, REVIEW_AT + 1, HORIZON)):
            raise ValueError(f"{day}: ETF の日足が欠けています")
        etf_paid = lambda a, b: float(etfmod.paid_between(etf_events, window[a], window[b]))
        closes = [topix[d][1] for d in tdays if d <= day]
        regime = above_sma(closes)
        returns, exits, bench = judgment_day_v11(paths, paids, etf, etf_paid, regime)
        days.append(dict(date=row["date"], picks=len(row["picks"]), regime_up=regime, returns=returns,
                         topix_pct=bench, exits=exits))
    summary = summarize(days)
    summary["ETF"] = summary.pop("TOPIX")
    return dict(protocol="exit-rules-v1.1", horizon=HORIZON, fee_one_way=FEE, benchmark="13060 ETF（分配金込み）",
                connect_successors=connect, dates=len(days), summary=summary, days=days)


def load_inputs_v11(backtest_path, cache_root, fins_root, extra_topix=None, successors_path=None):
    from . import etf as etfmod, swing_data
    import gzip
    from pathlib import Path

    backtest = json.loads(open(backtest_path, encoding="utf-8").read())
    successors = json.loads(Path(successors_path).read_text(encoding="utf-8"))["successors"] if successors_path else {}
    first = date.fromisoformat(backtest["rows"][0]["date"])
    sessions, bars, _, topix = swing_data.load(cache_root, first=first)
    codes = {c for r in backtest["rows"] for c in r["picks"]} | {s["to"] for s in successors.values()} | {etfmod.CODE}
    last = date.fromisoformat(backtest["rows"][-1]["date"])
    end = sessions[sessions.index(last) + HORIZON]
    kept = {}
    for day, rows in bars():
        if day > end:
            break
        kept[day] = {c: (rows[c][0], rows[c][3], rows[c][6]) for c in codes if c in rows and rows[c]}
    rows_by_code = {}
    for path in sorted(Path(fins_root).glob("*.json.gz")):
        for r in json.loads(gzip.open(path).read()):
            if r.get("Code") in codes:
                rows_by_code.setdefault(r["Code"], []).append(r)
    all_sessions, _, _, _ = swing_data.load(cache_root)
    dividends, estimated = dividend_events_from_cache(rows_by_code, all_sessions)
    etf_events = etfmod.ex_dates(etfmod.load_distributions(), all_sessions)
    topix = {**(extra_topix or {}), **topix}
    sessions = [d for d in sessions if d <= end]
    return backtest, sessions, kept.__getitem__, topix, successors, dividends, estimated, etf_events
