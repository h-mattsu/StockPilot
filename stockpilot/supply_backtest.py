"""Replay of docs/analysis/supply-demand/protocol.md (supply-demand-v1).

Does adding earnings revisions and supply-demand measures to price-only measures improve the cross-sectional
ranking of the next month's excess return over TOPIX? Decision days follow the weekly margin balances: the
reference date plus two sessions, when JPX publishes at 16:30. Entry is the next session's open.

Pure Python over the caches in ``data/swing`` (daily bars) and ``data/supply`` (rows per session); one pass keeps a
rolling window for the measures, a second pass reads the outcome prices.
"""

from collections import deque
from datetime import date, datetime, time, timedelta
import json
from math import sqrt
from pathlib import Path
from statistics import fmean

from . import supply_data, swing_data
from .review import version_info

RULE_VERSION = "supply-demand-v1"
FIRST_REFERENCE, LAST_REFERENCE = date(2017, 1, 6), date(2026, 9, 18)
CALIBRATION_END = date(2021, 12, 24)  # reference dates up to this one calibrate; the rest score
PUBLICATION_LAG = 2  # sessions from the reference date to JPX's 16:30 release
HORIZONS = (5, 20)
MAIN_HORIZON = 20
LIQUIDITY_YEN = 100_000_000
HISTORY = 130
REVISION_WINDOW = 60
SHORT_REPORT_DAYS = 90
FINS_CUTOFF = time(17, 0)
COST_PCT = 0.20
SIGNS = {"B1": 1, "B2": -1, "R1": 1, "S1": -1, "S2": 1, "S3": -1}
SCREENED = ("R1", "S1", "S2", "S3")
SCREEN_T = 1.5
PASS_T = 2.0
POSITIVE_SHARE = 0.55
YEARS_NEEDED = 3
TOP_SHARE = 0.20


def number(value):
    if value in (None, "", "-", "*"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- statistics

def ranks(values):
    """Average ranks from 0 to n - 1; ties share their mean rank."""
    order = sorted(range(len(values)), key=values.__getitem__)
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2
        i = j + 1
    return out


def percentiles(values):
    n = len(values)
    return [r / (n - 1) for r in ranks(values)] if n > 1 else [0.5] * n


def pearson(xs, ys):
    if len(xs) < 3:
        return None
    mx, my = fmean(xs), fmean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def spearman(xs, ys):
    return pearson(ranks(xs), ranks(ys))


def t_value(values):
    if len(values) < 3:
        return None
    mean = fmean(values)
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return mean / sqrt(var / len(values)) if var > 0 else None


def thinned_t(series, step):
    """Smallest t value over the ``step`` ways to keep every step-th decision day (non-overlapping windows)."""
    found = [t_value([v for v in series[offset::step] if v is not None]) for offset in range(step)]
    found = [t for t in found if t is not None]
    return min(found) if found else None


# ---------------------------------------------------------------- inputs per decision day

def reference_dates(root, sessions):
    """Weekly margin reference dates inside the protocol's window that have rows."""
    out = []
    for day in sessions:
        if FIRST_REFERENCE - timedelta(days=35) <= day <= LAST_REFERENCE:
            rows = supply_data.read(root, "margin", day)
            if rows:
                out.append(day)
    return out


def margin_table(rows):
    table = {}
    for row in rows or []:
        long, short = number(row.get("LongVol")), number(row.get("ShrtVol"))
        if long is not None and short is not None:
            table[row["Code"]] = (long, short)
    return table


class ShortReports:
    """Latest reported short position per (issue, holder), filled session by session.

    ``strict`` is the definition of protocol-v2 amendment 1 and of ``stockpilot.supply.short_positions``: a holder's
    latest report is the one with the latest (disclosure, calculation) date, and a report disclosed on the decision
    day (published at 18:00, after the 17:00 data cut) is used from the next session. The default keeps the v1
    replay as it was run: the last row read wins and reports disclosed on the decision day are counted.
    """

    def __init__(self, strict=False):
        self.latest = {}
        self.strict = strict

    def add(self, rows):
        for row in rows or []:
            ratio = number(row.get("ShrtPosToSO"))
            if ratio is None:
                continue
            holder = (row["Code"], row.get("SSName"), row.get("FundName"), row.get("DICName"))
            when = date.fromisoformat(row["DiscDate"])
            if self.strict:  # every report kept until a decision day settles which one is the latest usable
                self.latest.setdefault(holder, []).append(((when, row.get("CalcDate") or ""), ratio))
            elif holder not in self.latest or self.latest[holder][0] <= when:
                self.latest[holder] = (when, ratio)

    def totals(self, day):
        out = {}
        for (code, *_), held in self.latest.items():
            if self.strict:
                usable = [r for r in held if r[0][0] < day]
                if not usable:
                    continue
                best = max(reversed(usable), key=lambda r: r[0])  # ties: the last row read, as in the input
                held[:] = [best] + [r for r in held if r[0][0] >= day]  # earlier reports can never win again
                when, ratio = best[0][0], best[1]
            else:
                when, ratio = held
                if when > day:
                    continue
            if day - timedelta(days=SHORT_REPORT_DAYS) <= when:
                out[code] = out.get(code, 0.0) + ratio
        return out


class Forecasts:
    """Operating-profit forecasts per issue: (published, fiscal year end, forecast), in publication order."""

    def __init__(self):
        self.by_code = {}

    def add(self, rows):
        for row in rows or []:
            try:
                published = datetime.combine(date.fromisoformat(row["DiscDate"]), time.fromisoformat(row["DiscTime"]))
            except (KeyError, TypeError, ValueError):
                continue
            pairs = []
            for end, fields in ((row.get("CurFYEn"), ("FOP", "FNCOP")), (row.get("NxtFYEn"), ("NxFOP", "NxFNCOP"))):
                value = next((number(row.get(f)) for f in fields if number(row.get(f)) is not None), None)
                if end and value is not None:
                    pairs.append((end, value))
            if pairs:
                self.by_code.setdefault(row["Code"], []).append((published, pairs))

    def revision(self, code, day, window_start):
        """Protocol R1: latest disclosure inside the window against the previous forecast for the same year."""
        cutoff = datetime.combine(day, FINS_CUTOFF)
        known = [r for r in self.by_code.get(code, []) if r[0] <= cutoff]
        if not known:
            return 0.0
        known.sort(key=lambda r: r[0])
        published, pairs = known[-1]
        if published.date() < window_start:
            return 0.0
        upcoming = sorted((end, value) for end, value in pairs if end >= str(day))
        if not upcoming:
            return 0.0
        end, new = upcoming[0]
        for _, earlier in reversed(known[:-1]):
            old = next((v for e, v in earlier if e == end), None)
            if old is not None:
                return (new - old) / abs(old) if old else 0.0
        return 0.0


# ---------------------------------------------------------------- the replay

def slim(bars):
    """{code: (adj open, adj close, raw close, turnover)}"""
    return {c: (v[0], v[3], v[6], v[5]) for c, v in bars.items() if v[3] is not None}


def measures(bar_root, supply_root, log=print):
    sessions, bars, masters, topix = swing_data.load(bar_root)
    index = {d: i for i, d in enumerate(sessions)}
    references = reference_dates(supply_root, sessions)
    decisions = {}
    for n, reference in enumerate(references):
        if reference < FIRST_REFERENCE or n < 4 or index[reference] + PUBLICATION_LAG >= len(sessions):
            continue
        decisions[sessions[index[reference] + PUBLICATION_LAG]] = (reference, references[n - 4])
    window = deque(maxlen=HISTORY)
    shorts, forecasts = ShortReports(), Forecasts()
    out = {}
    for day, raw in bars():
        window.append((day, slim(raw)))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        forecasts.add(supply_data.read(supply_root, "fins_summary", day))
        if day not in decisions or len(window) < HISTORY:
            continue
        reference, before = decisions[day]
        at = {d: i for i, (d, _) in enumerate(window)}
        now, back5, back120 = window[-1][1], window[-6][1], window[-121][1]
        oldest = window[0][1]
        ref_bars, before_bars = window[at[reference]][1], window[at[before]][1] if before in at else {}
        margin_now = margin_table(supply_data.read(supply_root, "margin", reference))
        margin_before = margin_table(supply_data.read(supply_root, "margin", before))
        reported = shorts.totals(day)
        market = masters.get(f"{day:%Y-%m}", {})
        revision_start = window[-REVISION_WINDOW][0]
        last20 = [w[1] for w in list(window)[-20:]]
        rows = {}
        for code, (_, close, _, _) in now.items():
            if code not in market or code not in oldest or code not in back5 or code not in back120:
                continue
            turnover = [b[code][3] for b in last20 if code in b and b[code][3] is not None]
            if len(turnover) < 15 or fmean(turnover) < LIQUIDITY_YEN or code not in margin_now:
                continue
            long, short = margin_now[code]
            row = dict(B1=back5[code][1] / back120[code][1] - 1, B2=close / back5[code][1] - 1,
                       R1=forecasts.revision(code, day, revision_start), S3=reported.get(code, 0.0),
                       S2=short / (long + short) if long + short > 0 else None, S1=None)
            if code in margin_before and code in ref_bars and code in before_bars:
                factor_now = ref_bars[code][1] / ref_bars[code][2] if ref_bars[code][2] else None
                factor_before = before_bars[code][1] / before_bars[code][2] if before_bars[code][2] else None
                if factor_now and factor_before and abs(factor_now / factor_before - 1) < 0.001:
                    row["S1"] = (long - margin_before[code][0]) * ref_bars[code][2] / fmean(turnover)
            rows[code] = row
        out[day] = dict(reference=str(reference), rows=rows)
        if len(out) % 50 == 0:
            log(f"measures {day} ({len(out)} days)")
    return sessions, out, topix


def outcomes(bar_root, sessions, decided, topix):
    """Excess return over TOPIX from the next open to the h-th session's close, per decision day and issue."""
    index = {d: i for i, d in enumerate(sessions)}
    needs = {}
    for day in decided:
        i = index[day]
        if i + max(HORIZONS) < len(sessions):
            for role, offset in (("open", 1), *((h, h) for h in HORIZONS)):
                needs.setdefault(sessions[i + offset], []).append((day, role))
    prices = {day: {} for day in decided}
    _, bars, _, _ = swing_data.load(bar_root)
    for day, raw in bars():
        for decision, role in needs.get(day, ()):
            codes = decided[decision]["rows"]
            prices[decision][role] = {c: (raw[c][0] if role == "open" else raw[c][3]) for c in codes if c in raw}
    out = {}
    for day, seen in prices.items():
        if "open" not in seen or any(h not in seen for h in HORIZONS):
            continue
        i = index[day]
        entry_day = sessions[i + 1]
        result = {}
        for h in HORIZONS:
            exit_day = sessions[i + h]
            market = topix[exit_day][1] / topix[entry_day][0] - 1
            result[h] = {c: (seen[h][c] / seen["open"][c] - 1 - market) * 100
                         for c in seen["open"] if seen["open"][c] and seen[h].get(c) is not None}
        out[day] = result
    return out


def scores(rows, names):
    """Sign-adjusted percentile ranks averaged over ``names``, on the issues where every name is present."""
    codes = [c for c, r in rows.items() if all(r[n] is not None for n in names)]
    total = {c: 0.0 for c in codes}
    for name in names:
        for code, p in zip(codes, percentiles([SIGNS[name] * rows[c][name] for c in codes])):
            total[code] += p / len(names)
    return total


def daily(decided, returns, names, h, sample=None):
    """Per decision day: rank IC, top-quintile excess over the sample mean, and the year."""
    out = []
    for day in sorted(returns):
        rows = decided[day]["rows"]
        if sample is not None:
            rows = {c: r for c, r in rows.items() if all(r[n] is not None for n in sample)}
        score = scores(rows, names)
        codes = [c for c in score if c in returns[day][h]]
        if len(codes) < 30:
            out.append(dict(day=day, ic=None))
            continue
        xs, ys = [score[c] for c in codes], [returns[day][h][c] for c in codes]
        top = sorted(codes, key=score.get, reverse=True)[:max(1, int(len(codes) * TOP_SHARE))]
        out.append(dict(day=day, ic=spearman(xs, ys), issues=len(codes),
                        top_excess=fmean(returns[day][h][c] for c in top) - fmean(ys)))
    return out


def summary(series, h):
    ics = [s["ic"] for s in series]
    valid = [v for v in ics if v is not None]
    step = 4 if h == MAIN_HORIZON else 1
    years = {}
    for s in series:
        if s["ic"] is not None:
            years.setdefault(s["day"].year, []).append(s["ic"])
    return dict(days=len(valid), mean_ic=round(fmean(valid), 4) if valid else None,
                t=round(thinned_t(ics, step), 2) if thinned_t(ics, step) is not None else None,
                positive_share=round(sum(v > 0 for v in valid) / len(valid), 3) if valid else None,
                top_excess_pct=round(fmean(s["top_excess"] for s in series if s["ic"] is not None), 3)
                if valid else None,
                years={y: round(fmean(v), 4) for y, v in sorted(years.items())},
                mean_issues=round(fmean(s["issues"] for s in series if s["ic"] is not None)) if valid else None)


def criteria(stats):
    return {
        "1_mean_ic_and_t": bool(stats["mean_ic"] and stats["mean_ic"] > 0 and stats["t"] and stats["t"] >= PASS_T),
        "2_positive_share": bool(stats["positive_share"] and stats["positive_share"] >= POSITIVE_SHARE),
        "3_top_quintile": bool(stats["top_excess_pct"] and stats["top_excess_pct"] > COST_PCT),
        "4_years": sum(v > 0 for v in stats["years"].values()) >= YEARS_NEEDED,
    }


def improvement(base, richer, h):
    """Mean and thinned t of the per-day IC difference (richer minus base) over shared days."""
    diffs = [(r["ic"] - b["ic"]) if r["ic"] is not None and b["ic"] is not None else None
             for b, r in zip(base, richer)]
    valid = [d for d in diffs if d is not None]
    t = thinned_t(diffs, 4 if h == MAIN_HORIZON else 1)
    return dict(mean_diff=round(fmean(valid), 4) if valid else None, t=round(t, 2) if t is not None else None,
                passed=bool(valid and fmean(valid) > 0 and t is not None and t >= PASS_T))


def run(bar_root="data/swing", supply_root="data/supply", out_dir="docs/analysis/supply-demand", log=print):
    sessions, decided, topix = measures(bar_root, supply_root, log)
    returns = outcomes(bar_root, sessions, decided, topix)
    periods = {"calibration": lambda d: date.fromisoformat(decided[d]["reference"]) <= CALIBRATION_END,
               "scoring": lambda d: date.fromisoformat(decided[d]["reference"]) > CALIBRATION_END}
    split = {name: {d: returns[d] for d in returns if keep(d)} for name, keep in periods.items()}
    report = dict(rule_version=RULE_VERSION, **version_info(), decision_days={k: len(v) for k, v in split.items()},
                  excluded_without_outcome={
                      k: sum(len(decided[d]["rows"]) - len(v[d][MAIN_HORIZON]) for d in v) for k, v in split.items()},
                  measures={}, stages={})
    for name in SIGNS:
        report["measures"][name] = {
            period: {h: summary(daily(decided, rets, [name], h), h) for h in HORIZONS}
            for period, rets in split.items()}
    screened = [n for n in SCREENED if (lambda s: s["mean_ic"] and s["mean_ic"] > 0 and s["t"] and s["t"] >= SCREEN_T)(
        report["measures"][n]["calibration"][MAIN_HORIZON])]
    report["screened_into_scoring"] = screened
    for name in SIGNS:
        stats = report["measures"][name]["scoring"][MAIN_HORIZON]
        report["measures"][name]["criteria"] = criteria(stats) if name in screened else "予備選抜で除外"
    supply_names = [n for n in screened if n.startswith("S")]
    stage_names = {"1_price": ["B1", "B2"], "2_revision": ["B1", "B2", "R1"],
                   "3_supply": ["B1", "B2", "R1", *supply_names]}
    sample = stage_names["3_supply"]
    for h in HORIZONS:
        series = {k: daily(decided, split["scoring"], names, h, sample=sample) for k, names in stage_names.items()}
        report["stages"][h] = dict(sample=sample, **{k: summary(v, h) for k, v in series.items()},
                                   revision_over_price=improvement(series["1_price"], series["2_revision"], h),
                                   supply_over_revision=improvement(series["2_revision"], series["3_supply"], h)
                                   if supply_names else "需給の指標が予備選抜を通らなかった")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str) + "\n",
                                      encoding="utf-8")
    return report


# ---------------------------------------------------------------- v2: reported short positions as an "avoid" rule
# docs/analysis/supply-demand/protocol-v2.md

V2_VERSION = "supply-demand-v2"


def week_ends(sessions, first, last):
    """The last session of each calendar week between ``first`` and ``last``."""
    out = {}
    for day in sessions:
        if first <= day <= last:
            out[day.isocalendar()[:2]] = day
    return sorted(out.values())


def avoid_measures(bar_root, supply_root, days, strict=True):
    """Per decision day: S3 (reported short positions), 20-session turnover and sector for the v2 universe.

    ``strict`` (amendment 1, the default) counts only reports usable at the 17:00 data cut; False is the S3 of v1.
    """
    sessions, bars, masters, topix = swing_data.load(bar_root, None, max(days))
    wanted = set(days)
    window = deque(maxlen=HISTORY)
    shorts = ShortReports(strict)
    out = {}
    for day, raw in bars():
        window.append((day, slim(raw)))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        if day not in wanted or len(window) < HISTORY:
            continue
        now, oldest = window[-1][1], window[0][1]
        market = masters.get(f"{day:%Y-%m}", {})
        sectors = read_sectors(supply_root, day)
        last20 = [w[1] for w in list(window)[-20:]]
        reported = shorts.totals(day)
        rows = {}
        for code in now:
            if code not in market or code not in oldest:
                continue
            turnover = [b[code][3] for b in last20 if code in b and b[code][3] is not None]
            if len(turnover) < 15 or fmean(turnover) < LIQUIDITY_YEN:
                continue
            rows[code] = dict(S3=reported.get(code, 0.0), size=fmean(turnover), sector=sectors.get(code))
        out[day] = dict(rows=rows)
    all_sessions = [date.fromisoformat(d) for d in json.loads((Path(bar_root) / "sessions.json").read_text())]
    return all_sessions, out, topix


def read_sectors(supply_root, day):
    import gzip

    path = Path(supply_root) / "sector33" / f"{day:%Y-%m}.json.gz"
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as src:
        return json.load(src)


def residual(ys, xs):
    mx, my = fmean(xs), fmean(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / vx if vx else 0.0
    return [y - my - slope * (x - mx) for x, y in zip(xs, ys)]


def neutral_ic(rows, returns, codes):
    """Rank IC of −S3 with the return after removing sector means and then size (20-session turnover)."""
    s = percentiles([-rows[c]["S3"] for c in codes])
    y = percentiles([returns[c] for c in codes])
    z = percentiles([rows[c]["size"] for c in codes])
    groups = {}
    for i, code in enumerate(codes):
        groups.setdefault(rows[code]["sector"], []).append(i)
    for values in (s, y, z):
        for members in groups.values():
            mean = fmean(values[i] for i in members)
            for i in members:
                values[i] -= mean
    return pearson(residual(s, z), residual(y, z))


def avoid_test(bar_root="data/swing", supply_root="data/supply", first=None, last=None, h=MAIN_HORIZON, strict=True):
    """Most-shorted fifth against the whole universe, per weekly decision day."""
    sessions = [date.fromisoformat(d) for d in json.loads((Path(bar_root) / "sessions.json").read_text())]
    days = week_ends(sessions, first, last)
    sessions, decided, topix = avoid_measures(bar_root, supply_root, days, strict)
    returns = outcomes(bar_root, sessions, decided, topix) if decided else {}
    weeks = []
    for day in sorted(returns):
        rows, rets = decided[day]["rows"], returns[day][h]
        codes = [c for c in rows if c in rets]
        if len(codes) < 30:
            continue
        top = sorted(codes, key=lambda c: rows[c]["S3"], reverse=True)[:max(1, int(len(codes) * TOP_SHARE))]
        everyone = fmean(rets[c] for c in codes)
        weeks.append(dict(day=str(day), issues=len(codes), shorted_minus_all_pct=fmean(rets[c] for c in top) - everyone,
                          neutral_ic=neutral_ic(rows, rets, codes)))
    gaps = [w["shorted_minus_all_pct"] for w in weeks]
    ics = [w["neutral_ic"] for w in weeks if w["neutral_ic"] is not None]
    return dict(rule_version=V2_VERSION, **version_info(), first=str(first), last=str(last), horizon=h,
                weeks=len(weeks), decision_days_without_outcome=len(days) - len(weeks),
                shorted_minus_all_pct=round(fmean(gaps), 3) if gaps else None,
                negative_share=round(sum(g < 0 for g in gaps) / len(gaps), 3) if gaps else None,
                neutral_ic=round(fmean(ics), 4) if ics else None,
                criteria=dict(gap_below_cost=bool(gaps) and fmean(gaps) < -COST_PCT,
                              negative_share=bool(gaps) and sum(g < 0 for g in gaps) / len(gaps) >= POSITIVE_SHARE,
                              neutral_ic_positive=bool(ics) and fmean(ics) > 0),
                detail=weeks)
