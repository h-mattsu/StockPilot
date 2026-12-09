"""Sell a holding after a large cut to its operating-profit forecast (revision-exit-v1).

Fixed in ``docs/analysis/revision-exit/protocol.md``. Every large Prime (formerly First Section) stock is treated as
bought at the open after a judgment date and held 60 sessions. When the company cuts the same fiscal year's
operating-profit forecast to 80% or less of the previous positive forecast, rule A sells at the next executable open
and holds the TOPIX ETF until the 60th close. A is compared with holding the stock (H) and with the ETF from day 1 (E).
"""

from datetime import date, time
import gzip
import json
from pathlib import Path
import random
from statistics import fmean

from . import etf as etfmod
from .exit_rules import FEE, HORIZON, leg, tail

STEP = 20
CUT = 0.80
MIN_TURNOVER = 500_000_000
MARKETS = frozenset({"0101", "0111"})  # First Section, then Prime from 2022-04
UNUSED_FIRST, UNUSED_LAST_EXIT = date(2017, 7, 3), date(2022, 6, 30)
REFERENCE_FIRST, REFERENCE_LAST = date(2022, 7, 1), date(2026, 8, 31)
MIN_EVENTS, MIN_MONTHS = 100, 24
OPEN = time(9, 0)


def number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def forecast_points(row, consolidated):
    """``(fiscal_year_end, operating_profit_forecast or None)`` pairs carried by one summary row."""
    fields = (("FOP", "CurFYEn"), ("NxFOP", "NxtFYEn")) if consolidated else (("FNCOP", "CurFYEn"),
                                                                            ("NxFNCOP", "NxtFYEn"))
    return [(row[end], number(row.get(field))) for field, end in fields if row.get(end)]


def find_cuts(rows):
    """Downward revisions and withdrawals in disclosure order.

    Returns ``(cuts, withdrawals)``; a cut is ``dict(code, disc_date, disc_time, fy_end, previous, new)``.
    """
    rows = sorted(rows, key=lambda r: (r["DiscDate"], r.get("DiscTime") or "", r.get("DiscNo") or ""))
    consolidated = {r["Code"] for r in rows if number(r.get("FOP")) is not None or number(r.get("NxFOP")) is not None}
    last, cuts, withdrawals = {}, [], 0
    for r in rows:
        code = r["Code"]
        for fy, value in forecast_points(r, code in consolidated):
            key = (code, fy)
            if value is None:
                if r.get("DocType") == "EarnForecastRevision" and last.get(key) is not None:
                    withdrawals += 1
                continue
            previous = last.get(key)
            if previous is not None and previous > 0 and value <= CUT * previous:
                cuts.append(dict(code=code, disc_date=r["DiscDate"], disc_time=r.get("DiscTime") or "",
                                 fy_end=fy, previous=previous, new=value))
            last[key] = value
    return cuts, withdrawals


def executable_index(cut, sessions, index):
    """Index of the first session whose open comes after the disclosure."""
    day = date.fromisoformat(cut["disc_date"])
    early = cut["disc_time"] and time.fromisoformat(cut["disc_time"]) < OPEN
    for n in range(index.get(day, 0), len(sessions)):
        if sessions[n] > day or (sessions[n] == day and early):
            return n
    return None


def judgment_indices(sessions, first, last_day=None, last_exit=None):
    start = next(n for n, d in enumerate(sessions) if d >= first)
    out = []
    for n in range(start, len(sessions) - HORIZON, STEP):
        if last_day and sessions[n] > last_day:
            break
        if last_exit and sessions[n + HORIZON] > last_exit:
            break
        out.append(n)
    return out


def bootstrap_lower(events, stat, reps=10_000, seed=0, q=0.05):
    """Lower ``q`` point of ``stat`` over events resampled by the calendar month of their disclosure."""
    months = {}
    for e in events:
        months.setdefault(e["disc_date"][:7], []).append(e)
    keys = sorted(months)
    rng = random.Random(seed)
    values = []
    for _ in range(reps):
        sample = [e for _ in keys for e in months[rng.choice(keys)]]
        values.append(stat(sample))
    values.sort()
    return values[int(q * reps)]


def summarize(events):
    if not events:
        return dict(events=0)
    a, h, e = ([x[k] for x in events] for k in ("A", "H", "E"))
    worst = lambda xs, key: tail([x[key] for x in xs])
    improvement = lambda xs: worst(xs, "A") - worst(xs, "H")
    mean_gap = lambda xs: fmean(x["A"] - x["H"] for x in xs)
    months = sorted({x["disc_date"][:7] for x in events})
    years = sorted({x["disc_date"][:4] for x in events})
    out = dict(events=len(events), months=len(months),
               by_year={y: dict(events=sum(x["disc_date"].startswith(y) for x in events),
                                a_minus_h_pt=round(fmean(x["A"] - x["H"] for x in events
                                                         if x["disc_date"].startswith(y)), 3)) for y in years},
               mean_pct=dict(A=round(fmean(a), 3), H=round(fmean(h), 3), E=round(fmean(e), 3)),
               worst10_mean_pct=dict(A=round(tail(a), 3), H=round(tail(h), 3), E=round(tail(e), 3)),
               a_minus_h_pt=round(mean_gap(events), 3), a_minus_e_pt=round(fmean(x["A"] - x["E"] for x in events), 3),
               a_better_than_h=f"{sum(x['A'] > x['H'] for x in events)}/{len(events)}",
               worst10_improvement_pt=round(improvement(events), 3))
    out["worst10_improvement_lower_5pct"] = round(bootstrap_lower(events, improvement), 3)
    out["a_minus_h_lower_5pct"] = round(bootstrap_lower(events, mean_gap), 3)
    if len(events) < MIN_EVENTS or len(months) < MIN_MONTHS:
        out["adopted"] = f"評価不能（きっかけ {len(events)}/{MIN_EVENTS} 件、{len(months)}/{MIN_MONTHS} か月）"
    else:
        out["adopted"] = bool(out["worst10_improvement_pt"] >= 1 and out["worst10_improvement_lower_5pct"] >= 1
                              and out["a_minus_h_pt"] >= -0.3 and out["a_minus_h_lower_5pct"] >= -0.3)
    return out


def run(cache_root, fins_root):
    from . import swing_data
    from .exit_rules import dividend_events_from_cache

    keep = ("Code", "DiscDate", "DiscTime", "DiscNo", "DocType", "CurFYEn", "NxtFYEn", "FOP", "NxFOP", "FNCOP",
            "NxFNCOP")
    files = sorted(Path(fins_root).glob("*.json.gz"))
    slim = []
    for path in files:
        with gzip.open(path, "rb") as stream:
            slim += [{k: r.get(k) for k in keep} for r in json.loads(stream.read())]
    cuts, withdrawals = find_cuts(slim)
    del slim
    by_code = {}
    for c in cuts:
        by_code.setdefault(c["code"], []).append(c)

    sessions, bars, masters, _ = swing_data.load(cache_root)
    index = {d: n for n, d in enumerate(sessions)}
    for c in cuts:
        c["exec"] = executable_index(c, sessions, index)
    periods = dict(unused=judgment_indices(sessions, UNUSED_FIRST, last_exit=UNUSED_LAST_EXIT),
                   reference=judgment_indices(sessions, REFERENCE_FIRST, last_day=REFERENCE_LAST))
    judgment = {n: p for p, ns in periods.items() for n in ns}

    # Pass 1: the universe on each judgment date and the positions that meet a cut.
    universe, needed = {}, {etfmod.CODE}
    stream = bars()
    day_rows = {}
    for n, (day, rows) in enumerate(stream):
        if n in judgment:
            market = masters.get(f"{day:%Y-%m}", {})
            universe[n] = [c for c, b in rows.items() if market.get(c) in MARKETS and b and b[5] is not None
                           and b[5] >= MIN_TURNOVER]
        if n - 1 in judgment:
            universe[n - 1] = [c for c in universe[n - 1] if rows.get(c) and rows[c][0] is not None]
    positions, excluded_before = [], 0
    for n, codes in universe.items():
        for code in codes:
            for c in by_code.get(code, []):
                if c["exec"] is None:
                    continue
                k = c["exec"] - n
                if k == 1:
                    excluded_before += 1
                    break
                if 2 <= k <= HORIZON:
                    positions.append(dict(period=judgment[n], start=n, code=code, k=k, cut=c))
                    needed.add(code)
                    break
    windows = {}
    for p in positions:
        for m in range(p["start"], p["start"] + HORIZON + 1):
            windows.setdefault(m, set()).add(p["code"])

    # Pass 2: prices of the positions that met a cut, and the ETF.
    for n, (day, rows) in enumerate(bars()):
        want = windows.get(n, set()) | {etfmod.CODE}
        day_rows[n] = {c: (rows[c][0], rows[c][3], rows[c][6]) for c in want if rows.get(c)}

    rows_by_code = {}
    for path in files:
        with gzip.open(path, "rb") as stream:
            for r in json.loads(stream.read()):
                if r.get("Code") in needed:
                    rows_by_code.setdefault(r["Code"], []).append(r)
    dividends, _ = dividend_events_from_cache(rows_by_code, sessions)
    etf_events = etfmod.ex_dates(etfmod.load_distributions(), sessions)

    results = {"unused": [], "reference": []}
    delisted = {"unused": 0, "reference": 0}
    for p in positions:
        n0, code = p["start"], p["code"]
        bar = lambda k, c=code: day_rows.get(n0 + k, {}).get(c)

        def paid(a, b, c=code):
            total = 0.0
            for ex, amount in dividends.get(c, {}).items():
                if sessions[n0 + a] < ex <= sessions[n0 + b] and ex in index:
                    cum = day_rows.get(index[ex] - 1, {}).get(c)
                    if cum and cum[2]:
                        total += float(amount) * cum[1] / cum[2]
            return total

        etf_paid = lambda a, b: float(etfmod.paid_between(etf_events, sessions[n0 + a], sessions[n0 + b]))
        entry = bar(1)[0]
        last = max(k for k in range(1, HORIZON + 1) if bar(k) and bar(k)[1] is not None)
        if last < HORIZON:
            delisted[p["period"]] += 1
            hold = leg(entry, bar(last)[1], paid(1, last))
        else:
            hold = leg(entry, bar(HORIZON)[1], paid(1, HORIZON))
        j = next((k for k in range(p["k"], last + 1) if bar(k) and bar(k)[0] is not None), None)
        if j is None:
            rule = hold
        else:
            etf_in = day_rows[n0 + j][etfmod.CODE][0]
            rule = leg(entry, bar(j)[0], paid(1, j)) * leg(etf_in, day_rows[n0 + HORIZON][etfmod.CODE][1],
                                                           etf_paid(j, HORIZON))
        e = leg(day_rows[n0 + 1][etfmod.CODE][0], day_rows[n0 + HORIZON][etfmod.CODE][1], etf_paid(1, HORIZON))
        results[p["period"]].append(dict(judgment=str(sessions[n0]), code=code, sell_session=j,
                                         disc_date=p["cut"]["disc_date"], previous=p["cut"]["previous"],
                                         new=p["cut"]["new"], A=round(100 * (rule - 1), 4),
                                         H=round(100 * (hold - 1), 4), E=round(100 * (e - 1), 4)))
    return dict(protocol="revision-exit-v1", cut=CUT, horizon=HORIZON, fee_one_way=FEE,
                judgment_dates={k: len(v) for k, v in periods.items()},
                cuts_found=len(cuts), withdrawals=withdrawals, excluded_known_before_purchase=excluded_before,
                delisted=delisted, unused=summarize(results["unused"]), reference=summarize(results["reference"]),
                events=results)
