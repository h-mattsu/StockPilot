"""Stocks that beat 1306 over a month, every 10 sessions (protocol.md): what was known before, what came out during.

    cd docs/analysis/monthly-winners
    STOCKPILOT_ROOT=/workspaces/StockPilot PYTHONPATH=../../.. python3 winners.py build ROWS.json.gz
    STOCKPILOT_ROOT=/workspaces/StockPilot PYTHONPATH=../../.. python3 winners.py explore ROWS.json.gz

``build`` keeps one row per stock and start (features, 20-session excess return over 1306, the disclosures inside the
window) and the after-disclosure trades of part C. ``explore`` writes explore.json next to this file.
"""
import bisect
import gzip
import json
import os
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, median

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parent / "type-rules"))
sys.path.insert(0, str(HERE.parent / "weeks"))
from collect import Fins, num, op_of  # noqa: E402
from events import Prices, gz  # noqa: E402
from views10 import bps_of  # noqa: E402
from weeks import roe_of  # noqa: E402

ETF = "13060"
MIN_YEN = 1e8
BIG_YEN = 5e8
STEP = 10
H = 20
TOP = 0.05
FIRST = date(2017, 1, 1)
LAST_EXIT = date(2026, 12, 25)
PERIODS = {"explore": ("2017-01-01", "2021-12-31"), "holdout": ("2022-01-01", "2026-12-25")}
SHORT_DAYS = 90
KINDS = ("earn", "earn_up20", "earn_neg", "up", "down", "div_up")
FEATURES = ("ret20", "ret60", "ret250", "range20", "dev25", "from_high", "turn_ratio", "q_yoy", "q_yoy_prev",
            "margin_change", "plan_growth", "ups", "downs", "roe", "per", "pbr", "short_pct", "sector_ret20",
            "days_since_report")


def masters():
    return {p.stem: json.loads(p.read_text()) for p in (ROOT / "data" / "swing" / "master").glob("*.json")}


def changed(new, prev, up):
    """Forecast moved by 1% or more (any increase or decrease when the previous value was zero or below)."""
    if new is None or prev is None:
        return False
    if prev > 0:
        return new > prev * 1.01 if up else new < prev * 0.99
    return new > prev if up else new < prev


def disclosures():
    """[(code, day, kind)] from the statements and revisions: earnings, forecast up/down, dividend forecast up."""
    reports = defaultdict(list)
    fc, dv = {}, {}
    out = set()
    for p in sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz")):
        for r in gz(p):
            doc = r.get("DocType") or ""
            if "REIT" in doc:
                continue
            c, d = r["Code"], r["DiscDate"]
            if "FinancialStatements" in doc:
                prev = Fins.same_period_year_before(reports[c], r)
                a, b = op_of(r), op_of(prev) if prev else None
                out.add((c, d, "earn"))
                if a is not None and b and b > 0:
                    if a / b - 1 >= 0.20:
                        out.add((c, d, "earn_up20"))
                    if a / b - 1 < 0:
                        out.add((c, d, "earn_neg"))
                reports[c].append(r)
            if "FinancialStatements" in doc and r.get("CurPerType") == "FY":
                if r.get("NxtFYEn"):
                    if op_of(r, "NxF") is not None:
                        fc[(c, r["NxtFYEn"])] = op_of(r, "NxF")
                    if num(r.get("NxFDivAnn")) is not None:
                        dv[(c, r["NxtFYEn"])] = num(r.get("NxFDivAnn"))
                continue
            if r.get("CurPerType") != "FY" and "Revision" in doc:
                continue  # a revision of a half-year forecast
            key = (c, r.get("CurFYEn"))
            if not key[1]:
                continue
            f = op_of(r, "F")
            if f is not None:
                if changed(f, fc.get(key), True):
                    out.add((c, d, "up"))
                elif changed(f, fc.get(key), False):
                    out.add((c, d, "down"))
                fc[key] = f
            v = num(r.get("FDivAnn"))
            if v is not None:
                if key in dv and v > dv[key] + 1e-9:
                    out.add((c, d, "div_up"))
                dv[key] = v
    return sorted(out)


def nz(x):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else float(x)


def build(out_path):
    prices = Prices()
    S = prices.sessions
    ms = masters()
    je = prices.ci[ETF]
    events = disclosures()
    by_code = defaultdict(list)
    for c, d, k in events:
        by_code[c].append((d, k))
    print("disclosures", len(events), flush=True)

    first = next(i for i, s in enumerate(S) if s >= FIRST)
    points = []
    t = first
    while t + 1 + H - 1 < len(S) and S[t + H] <= LAST_EXIT:
        points.append(t)
        t += STEP

    def stock_cols(day):
        s33, market = prices.sectors(day), ms.get(f"{day:%Y-%m}", {})
        return {c: s33[c] for c in market if s33.get(c) not in (None, "9999") and c in prices.ci}

    def last_close(j, e, x):
        seg = prices.c[e:x + 1, j]
        ok = np.where(~np.isnan(seg))[0]
        return seg[ok[-1]] if len(ok) else np.nan

    fins = Fins()
    shorts, short_files, si = {}, sorted((ROOT / "data" / "supply" / "short_positions").glob("*.json.gz")), 0
    rows_out = []
    for n, t in enumerate(points):
        d, e, x = S[t], t + 1, t + H
        fins.upto(d)
        while si < len(short_files) and short_files[si].name[:10] < str(d):
            for r in gz(short_files[si]):
                key = (r.get("SSName"), r.get("DICName"), r.get("FundName"))
                stamp = (r["DiscDate"], r["CalcDate"])
                h = shorts.setdefault(r["Code"], {})
                if key not in h or stamp >= h[key][0]:
                    h[key] = (stamp, num(r.get("ShrtPosToSO")) or 0.0, r["DiscDate"])
            si += 1
        cut = str(d - timedelta(days=SHORT_DAYS))
        etf = float(prices.c[x, je] / prices.o[e, je] - 1)
        topix20 = float(prices.c[t, je] / prices.c[t - 20, je] - 1)
        ma200 = np.nanmean(prices.c[max(0, t - 199):t + 1, je])
        cols = stock_cols(d)
        rows = {}
        for c, sec in cols.items():
            j = prices.ci[c]
            if np.isnan(prices.turn20[t, j]) or prices.turn20[t, j] < MIN_YEN or np.isnan(prices.c[t, j]):
                continue
            op = prices.o[e, j]
            last = last_close(j, e, x)
            if np.isnan(op) or np.isnan(last):
                continue
            ct = prices.c[t, j]

            def ret(k):
                return nz(ct / prices.c[t - k, j] - 1) if t - k >= 0 else None

            hist = prices.c[max(0, t - 249):t + 1, j]
            past = prices.turn[max(0, t - 79):t - 19, j]
            rows[c] = dict(
                sector=sec, ex=round(100 * (float(last / op - 1) - etf), 3),
                turn20=float(prices.turn20[t, j]),
                ret20=ret(20), ret60=ret(60), ret250=ret(250) if t >= 250 else None,
                range20=nz(prices.rng20[t, j]),
                dev25=nz(ct / np.nanmean(prices.c[t - 24:t + 1, j]) - 1),
                from_high=nz(ct / np.nanmax(hist) - 1) if t >= 249 else None,
                turn_ratio=nz(prices.turn20[t, j] / np.nanmean(past)) if len(past) == 60 and np.nanmean(past) > 0 else None,
            )
        # sector momentum over the universe of this start
        by = defaultdict(list)
        for c, r in rows.items():
            if r["ret20"] is not None:
                by[r["sector"]].append(r["ret20"])
        sec20 = {k: mean(v) for k, v in by.items()}
        lo, hi = str(d), str(S[x])
        for c, r in rows.items():
            f = fins.facts(c, d)
            raw = nz(prices.raw[t, prices.ci[c]])
            bps = bps_of(fins, c, d)
            reps = [q["DiscDate"] for q in fins.reports.get(c, []) if q["DiscDate"] <= str(d)]
            evs = by_code.get(c, [])
            i = bisect.bisect_right(evs, (lo, "~"))
            inside = sorted({k for dd, k in evs[i:bisect.bisect_right(evs, (hi, "~"))]})
            r.update(
                q_yoy=f.get("q_yoy"), q_yoy_prev=f.get("q_yoy_prev"), margin_change=f.get("margin_change"),
                plan_growth=f.get("plan_growth"), ups=f.get("ups_12m"), downs=f.get("downs_12m"),
                roe=roe_of(fins, c, d),
                per=raw / f["eps_f"] if f.get("eps_f") and f["eps_f"] > 0 and raw else None,
                pbr=raw / bps if bps and bps > 0 and raw else None,
                short_pct=100 * sum(v[1] for v in shorts.get(c, {}).values() if v[2] >= cut),
                sector_ret20=sec20.get(r["sector"]),
                days_since_report=(d - date.fromisoformat(max(reps))).days if reps else None,
                events=inside,
            )
        rows_out.append(dict(start=str(d), entry=str(S[e]), exit=str(S[x]), etf=round(100 * etf, 3),
                             topix20=round(100 * topix20, 3), above200=bool(prices.c[t, je] > ma200), rows=rows))
        if n % 20 == 0:
            print(n, len(points), d, len(rows), flush=True)

    # part C: buy at the next open after each disclosure, hold 20 sessions
    day_index = np.array(S, dtype="datetime64[D]")
    univ = {}

    def universe_mean(e):
        if e not in univ:
            x = e + H - 1
            cols = stock_cols(S[e - 1])
            js = np.array([prices.ci[c] for c in cols])
            ok = (prices.turn20[e - 1, js] >= MIN_YEN) & ~np.isnan(prices.o[e, js]) & ~np.isnan(prices.c[x, js])
            js = js[ok]
            etf_r = prices.c[x, je] / prices.o[e, je] - 1
            univ[e] = float(100 * (np.mean(prices.c[x, js] / prices.o[e, js] - 1) - etf_r))
        return univ[e]

    trades = []
    for c, d, k in events:
        j = prices.ci.get(c)
        if j is None or d < "2017-01-01":
            continue
        e = int(np.searchsorted(day_index, np.datetime64(d), side="right"))
        x = e + H - 1
        if e < 21 or x >= len(S) or S[x] > LAST_EXIT:
            continue
        if np.isnan(prices.turn20[e - 1, j]) or prices.turn20[e - 1, j] < MIN_YEN:
            continue
        op, last = prices.o[e, j], prices.c[x, j]
        if np.isnan(op) or np.isnan(last) or np.isnan(prices.o[e, je]):
            continue
        etf_r = prices.c[x, je] / prices.o[e, je] - 1
        trades.append(dict(code=c, day=d, kind=k, entry=str(S[e]), ex=round(float(100 * (last / op - 1 - etf_r)), 3),
                           univ=round(universe_mean(e), 3)))
    with gzip.open(out_path, "wt") as fh:
        json.dump(dict(points=rows_out, trades=trades), fh)
    print("saved", out_path, len(rows_out), "points", sum(len(p["rows"]) for p in rows_out), "rows",
          len(trades), "trades")


def in_period(day, which):
    lo, hi = PERIODS[which]
    return lo <= day <= hi


def quintile_spread(points, key):
    """Per start: mean excess of the top 20% minus the bottom 20% of the feature, and the winners' share in its top 20%."""
    spreads, shares, regime = [], [], {True: [], False: []}
    for p in points:
        vals = [(r[key], r["ex"], r["win"]) for r in p["rows"].values() if r.get(key) is not None]
        if len(vals) < 100:
            continue
        vals.sort(key=lambda v: v[0])
        k = len(vals) // 5
        bottom, top = vals[:k], vals[-k:]
        s = mean(v[1] for v in top) - mean(v[1] for v in bottom)
        spreads.append(s)
        regime[p["topix20"] > 0].append(s)
        wins = [v for v in vals if v[2]]
        if wins:
            shares.append(sum(1 for v in top if v[2]) / len(wins))
    if not spreads:
        return None
    return dict(points=len(spreads), spread=round(mean(spreads), 2), positive=round(sum(s > 0 for s in spreads) / len(spreads), 2),
                winners_in_top20=round(mean(shares), 3) if shares else None,
                spread_topix_up=round(mean(regime[True]), 2) if regime[True] else None,
                spread_topix_down=round(mean(regime[False]), 2) if regime[False] else None)


def mark_winners(points):
    for p in points:
        exs = sorted((r["ex"] for r in p["rows"].values()), reverse=True)
        cut_w = exs[max(0, int(len(exs) * TOP) - 1)]
        cut_l = exs[-max(1, int(len(exs) * TOP))]
        for r in p["rows"].values():
            r["win"] = r["ex"] >= cut_w
            r["lose"] = r["ex"] <= cut_l


def explore(rows_path, which="explore"):
    data = gz(rows_path)
    points = [p for p in data["points"] if in_period(p["start"], which) and p["rows"]]
    mark_winners(points)
    a = {key: quintile_spread(points, key) for key in FEATURES}
    b = {}
    for k in KINDS:
        n_all = n_win = n_lose = has_all = has_win = has_lose = 0
        for p in points:
            for r in p["rows"].values():
                has = k in r["events"]
                n_all += 1
                has_all += has
                if r["win"]:
                    n_win += 1
                    has_win += has
                if r["lose"]:
                    n_lose += 1
                    has_lose += has
        b[k] = dict(all=round(has_all / n_all, 4), winners=round(has_win / n_win, 4), losers=round(has_lose / n_lose, 4),
                    lift_winners=round(has_win / n_win / (has_all / n_all), 2) if has_all else None,
                    lift_losers=round(has_lose / n_lose / (has_all / n_all), 2) if has_all else None)
    none = dict(all=0, winners=0, losers=0)
    for p in points:
        for r in p["rows"].values():
            if not r["events"]:
                none["all"] += 1
                none["winners"] += r["win"]
                none["losers"] += r["lose"]
    c = {}
    for k in KINDS:
        ts = [t for t in data["trades"] if t["kind"] == k and in_period(t["day"], which)]
        if not ts:
            continue
        years = defaultdict(list)
        for t in ts:
            years[t["day"][:4]].append(t["ex"] - t["univ"])
        c[k] = dict(n=len(ts), mean=round(mean(t["ex"] for t in ts), 2), median=round(median(t["ex"] for t in ts), 2),
                    positive=round(sum(t["ex"] > 0 for t in ts) / len(ts), 3),
                    vs_universe=round(mean(t["ex"] - t["univ"] for t in ts), 2),
                    universe=round(mean(t["univ"] for t in ts), 2),
                    by_year={y: round(mean(v), 2) for y, v in sorted(years.items())})
    wins = [r["ex"] for p in points for r in p["rows"].values() if r["win"]]
    cases = []
    for p in points:
        big = [(c_, r) for c_, r in p["rows"].items() if r["turn20"] >= BIG_YEN]
        if not big:
            continue
        c_, r = max(big, key=lambda v: v[1]["ex"])
        peers = [x["ex"] for x in p["rows"].values() if x["sector"] == r["sector"]]
        cases.append(dict(start=p["start"], exit=p["exit"], code=c_, sector=r["sector"], ex=r["ex"],
                          sector_ex=round(mean(peers), 2), etf=p["etf"], events=r["events"],
                          q_yoy=r["q_yoy"], ret20=r["ret20"], ret250=r["ret250"]))
    out = dict(period=which, points=len(points), rows=sum(len(p["rows"]) for p in points),
               winner_cut_mean=round(mean(wins), 2),
               A_known_before=a, B_inside_window=b, B_no_disclosure_share=dict(
                   all=round(none["all"] / sum(len(p["rows"]) for p in points), 3),
                   winners=round(none["winners"] / sum(r["win"] for p in points for r in p["rows"].values()), 3),
                   losers=round(none["losers"] / sum(r["lose"] for p in points for r in p["rows"].values()), 3)),
               C_buy_after=c, D_cases=cases)
    path = HERE / f"{which}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print("saved", path)


def top(p, key, frac, cache={}):
    """The value at the top ``frac`` of the feature among the stocks of start ``p`` that have it."""
    k = (p["start"], key, frac)
    if k not in cache:
        v = sorted(r[key] for r in p["rows"].values() if r.get(key) is not None)
        cache[k] = v[int(len(v) * (1 - frac))] if v else float("inf")
    return cache[k]


RULES = {  # rules-v1.md
    "R1": lambda p, r: r.get("roe") is not None and r["roe"] >= top(p, "roe", 0.2) and r["short_pct"] == 0,
    "R2": lambda p, r: (r.get("roe") is not None and r["roe"] >= top(p, "roe", 0.3)
                        and r.get("plan_growth") is not None and r["plan_growth"] >= top(p, "plan_growth", 0.3)
                        and r["short_pct"] == 0 and r.get("downs") == 0),
}


def half(day):
    return day[:4] + ("H1" if day[5:7] <= "06" else "H2")


def check(rows_path, which):
    data = gz(rows_path)
    points = [p for p in data["points"] if in_period(p["start"], which) and p["rows"]]
    out = {}
    for name, rule in RULES.items():
        per, halves, n = [], defaultdict(list), 0
        for p in points:
            picks = [r["ex"] for r in p["rows"].values() if rule(p, r)]
            if not picks:
                continue
            univ = mean(r["ex"] for r in p["rows"].values())
            per.append((mean(picks), univ))
            halves[half(p["start"])].append(mean(picks))
            n += len(picks)
        vs1306 = mean(x[0] for x in per)
        vsu = mean(x[0] - x[1] for x in per)
        hv = {h: round(mean(v), 2) for h, v in sorted(halves.items())}
        passed = vs1306 >= 0.5 and vsu >= 0.5 and sum(v > 0 for v in hv.values()) >= 6 and n >= 300
        out[name] = dict(points=len(per), picks=n, vs1306=round(vs1306, 2), vs_universe=round(vsu, 2),
                         halves=hv, halves_positive=sum(v > 0 for v in hv.values()), usable=passed)
    ts = [t for t in data["trades"] if t["kind"] == "earn_up20" and in_period(t["day"], which)]
    hv = defaultdict(list)
    for t in ts:
        hv[half(t["day"])].append(t["ex"] - t["univ"])
    out["reference_after_earn_up20"] = dict(
        n=len(ts), vs1306=round(mean(t["ex"] for t in ts), 2), vs_universe=round(mean(t["ex"] - t["univ"] for t in ts), 2),
        halves_vs_universe={h: round(mean(v), 2) for h, v in sorted(hv.items())})
    path = HERE / f"rules-{which}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    {"build": build, "explore": explore, "check": check}[sys.argv[1]](*sys.argv[2:])
