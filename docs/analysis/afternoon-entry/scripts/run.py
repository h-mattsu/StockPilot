"""protocol-v1 (docs/analysis/afternoon-entry/protocol-v1.md): shapes at 11:30 / 14:30, vs the same-day average.

Run: anvenv/bin/python run.py  -> results.csv, report tables on stdout
"""
import json

import numpy as np
import pandas as pd

S = pd.read_parquet("summary.parquet")
sessions = [pd.Timestamp(d) for d in json.load(open("/workspaces/StockPilot/data/swing/sessions.json"))]
sidx = {d: i for i, d in enumerate(sessions)}
S = S[S.day.isin(sidx)].copy()
S["si"] = S.day.map(sidx)
S = S.sort_values(["code", "si"])
g = S.groupby("code")
for k, name in [(1, "p"), (-1, "n1"), (-2, "n2")]:
    for col in ["si", "open", "close", "lo_day"]:
        S[f"{name}_{col}"] = g[col].shift(k)
ok_p = S.p_si == S.si - 1
S.loc[~ok_p, ["p_close"]] = np.nan
S.loc[S.n1_si != S.si + 1, ["n1_open", "n1_close", "n1_lo_day"]] = np.nan
S.loc[S.n2_si != S.si + 2, ["n2_close", "n2_lo_day"]] = np.nan
S = S[S.p_close.notna() & ((S.open / S.p_close - 1).abs() < 0.25)]

# regime of the morning (regime-map-v1; provisional = some value missing -> other)
rg = pd.read_csv("../downday/regime_map/regimes_by_day.csv", parse_dates=["day"])
rg["group"] = np.where(rg.provisional, "other",
                       np.where(rg.regime == "us_broad_down", "us_broad_down",
                                np.where(rg.regime.str.startswith("good_"), "good",
                                         np.where(rg.regime == "calm", "calm", "other"))))
S = S.merge(rg[["day", "group"]], on="day", how="left")
S["group"] = S.group.fillna("other")


def trades(point):
    T = S.copy()
    if point == "1130":
        price, hi, lo, entry = T.p1130, T.hi1130, T.lo1130, T.o1230
        exits = {"same_close": (T.close, T.lo_after1230),
                 "next_open": (T.n1_open, np.fmin(T.lo_after1230, T.n1_open)),
                 "next_close": (T.n1_close, np.fmin(T.lo_after1230, T.n1_lo_day)),
                 "day3_close": (T.n2_close, np.fmin(np.fmin(T.lo_after1230, T.n1_lo_day), T.n2_lo_day))}
    else:
        price, hi, lo, entry = T.p1430, T.hi1430, T.lo1430, T.close
        exits = {"next_open": (T.n1_open, T.n1_open),
                 "next_close": (T.n1_close, T.n1_lo_day),
                 "day3_close": (T.n2_close, np.fmin(T.n1_lo_day, T.n2_lo_day))}
    T["pos"] = price / T.p_close - 1
    T["rng"] = np.where(hi > lo, (price - lo) / (hi - lo), np.nan)
    T["entry"] = entry
    for e, (px, low) in exits.items():
        T[f"r_{e}"] = px / entry - 1
        T[f"t_{e}"] = low / entry - 1 <= -0.03
    T = T[price.notna() & entry.notna()]
    return T, list(exits)


SHAPES = {
    "pos<=-1%": lambda t: t.pos <= -0.01,
    "-1%<pos<0": lambda t: (t.pos > -0.01) & (t.pos < 0),
    "pos>=0": lambda t: t.pos >= 0,
    "near_low": lambda t: t.rng <= 0.2,
    "rebounded": lambda t: t.rng >= 0.5,
    "regime:us_broad_down": lambda t: t.group == "us_broad_down",
    "regime:good": lambda t: t.group == "good",
    "regime:calm": lambda t: t.group == "calm",
    "regime:other": lambda t: t.group == "other",
    "stopping(<=-1%&rebounded)": lambda t: (t.pos <= -0.01) & (t.rng >= 0.5),
    "falling(<=-1%&near_low)": lambda t: (t.pos <= -0.01) & (t.rng <= 0.2),
}

wl = pd.DataFrame(json.load(open("../terc/rows.json")))[["day", "code"]].drop_duplicates()
wl["day"] = pd.to_datetime(wl.day)
top = pd.read_parquet("top1000.parquet")
UNIV = {"watchlist": wl, "top1000": top}
HALVES = [("first", "2024-12-20", "2025-11-30"), ("second", "2025-12-01", "2026-12-23")]


def stat(T, mask, e):
    r = T[f"r_{e}"]
    v = T[r.notna()]
    m = mask.loc[v.index]
    allmean = v.groupby("day")[f"r_{e}"].mean()
    sel = v[m]
    if sel.empty:
        return None
    smean = sel.groupby("day")[f"r_{e}"].mean()
    diff = smean - allmean.loc[smean.index]
    nd = len(diff)
    t = diff.mean() / diff.std() * np.sqrt(nd) if nd > 2 and diff.std() > 0 else np.nan
    return dict(days=nd, trades=len(sel), mean=sel[f"r_{e}"].mean(), win=(sel[f"r_{e}"] > 0).mean(),
                touch3=sel[f"t_{e}"].mean(), diff=diff.mean(), t=t,
                base_mean=v[f"r_{e}"].mean(), base_touch3=v[f"t_{e}"].mean())


out = []
for uname, U in UNIV.items():
    for point in ("1130", "1430"):
        T, exits = trades(point)
        T = T.merge(U, on=["day", "code"])
        for hname, lo, hi in HALVES:
            H = T[(T.day >= lo) & (T.day <= hi)]
            for sname, f in SHAPES.items():
                mask = f(H).fillna(False)
                for e in exits:
                    s = stat(H, mask, e)
                    if s:
                        out.append(dict(universe=uname, point=point, shape=sname, exit=e, half=hname, **s))
R = pd.DataFrame(out)
R.to_csv("results.csv", index=False)

# protocol judgement: first half diff>0 & t>=2 (or diff<0 & t<=-2) -> second half once
w = R.pivot_table(index=["universe", "point", "shape", "exit"], columns="half",
                  values=["days", "trades", "mean", "diff", "t", "touch3"], aggfunc="first")
w.columns = [f"{a}_{b}" for a, b in w.columns]
w = w.reset_index()


def verdict(r):
    if r["shape"].startswith("regime:"):
        return "判定なし（同じ日の平均との差は定義上0）"
    if r.t_first >= 2 and r.diff_first > 0:
        return "残った" if (r.diff_second > 0 and r.t_second >= 2) else "確認できない" if r.diff_second > 0 else "消えた"
    if r.t_first <= -2 and r.diff_first < 0:
        return "残った（避ける）" if (r.diff_second < 0 and r.t_second <= -2) else "確認できない（避ける）" if r.diff_second < 0 else "消えた（避ける）"
    return "候補外"


w["verdict"] = w.apply(verdict, axis=1)
w.to_csv("verdicts.csv", index=False)
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 300)
cols = ["universe", "point", "shape", "exit", "trades_first", "diff_first", "t_first", "trades_second", "diff_second",
        "t_second", "mean_first", "mean_second", "touch3_first", "touch3_second", "verdict"]
print(w[w.verdict != "候補外"][cols].round(4).to_string())
print(w.verdict.value_counts().to_string())
