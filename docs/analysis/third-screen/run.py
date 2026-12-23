"""protocol-v1 of docs/analysis/third-screen: A1, A2, B1, B2, C1.

Run with pandas (data under /workspaces/StockPilot/data): python run.py > result tables
"""
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path("/workspaces/StockPilot/data")
cols = ["day", "code", "market", "price", "ret5", "dist_sma60", "cc", "oc", "fwd1", "low_from_open",
        "open_to_close3", "open_to_close5"]
ALL = pd.read_parquet(DATA / "downday/panel.parquet", columns=cols)
sessions = sorted(ALL.day.unique())
next_session = dict(zip(sessions[:-1], sessions[1:]))

# the next day's oc of the same code (from the whole panel: the next row only has to exist, not to pass the filter)
nxt = ALL[["day", "code", "oc"]].rename(columns={"oc": "oc_next"})
nxt["day"] = nxt.day.map({v: k for k, v in next_session.items()})
P = ALL[ALL.market.isin(["0101", "0111"]) & (ALL.price * 100 <= 500_000)].copy()
P = P.merge(nxt.dropna(subset=["day"]), on=["day", "code"], how="left")
P["night"] = (1 + P.fwd1) / (1 + P.oc_next) - 1

HALVES = [("発見用", "2016-12-01", "2023-12-31"), ("確認用", "2024-01-01", "2026-12-31")]


def tstat(x):
    x = x.dropna()
    return (x.mean() / x.std() * np.sqrt(len(x))) if len(x) > 2 and x.std() > 0 else np.nan


def welch(a, b):
    a, b = a.dropna(), b.dropna()
    return (a.mean() - b.mean()) / np.sqrt(a.var() / len(a) + b.var() / len(b))


rows = []


def add(name, half, h, y, base_byday, extra, diff_t=None):
    byday = h.groupby("day")[[y] + list(extra)].mean()
    diff = byday[y] - base_byday.reindex(byday.index)
    rows.append({"案": name, "期間": half, "件数": h[y].notna().sum(), "日数": len(byday),
                 "平均%": byday[y].mean() * 100, "t": tstat(byday[y]), "勝率%": (h[y].dropna() > 0).mean() * 100,
                 "差%": diff.mean() * 100, "差_t": tstat(diff) if diff_t is None else diff_t,
                 **{label: byday[col].mean() * 100 for col, label in extra.items()}})


# ---------- A ----------
missing = P.night.isna().sum()
for half, lo, hi in HALVES:
    h = P[(P.day >= lo) & (P.day <= hi)].dropna(subset=["night"])
    base = h.groupby("day").night.mean()
    h = h.assign(night_m3=(h.night <= -0.03).astype(float))
    ex = {"fwd1": "参考_翌日引け%", "oc_next": "参考_翌日日中%", "night_m3": "夜に-3%以下の割合%"}
    add("A1 引けで買って翌朝の寄りで売る（全銘柄）", half, h, "night", base * 0, ex)
    low = h[h.cc <= h.groupby("day").cc.transform(lambda s: s.quantile(0.2))]
    add("A2 A1のうち当日の下位20%", half, low, "night", base, ex)

# ---------- B ----------
P["rel5"] = P.ret5 - P.groupby("day").ret5.transform("median")
b = P.dropna(subset=["rel5"])
B1 = b[b.rel5 <= b.groupby("day").rel5.transform(lambda s: s.quantile(0.1))].copy()
B1["m3"] = (B1.low_from_open <= -0.03).astype(float)
for half, lo, hi in HALVES:
    h = P[(P.day >= lo) & (P.day <= hi)]
    base = h.groupby("day").open_to_close3.mean()
    ex = {"m3": "当日-3%の割合%", "oc": "当日引け%", "open_to_close5": "5日目%"}
    s = B1[(B1.day >= lo) & (B1.day <= hi)]
    add("B1 5日の下げが下位10%", half, s, "open_to_close3", base, ex)
    add("B2 B1のうち60日平均より上", half, s[s.dist_sma60 > 0], "open_to_close3", base, ex)

# ---------- C ----------
days = pd.Series(sessions)
month_end = set(days[days.dt.to_period("M") != days.shift(-1).dt.to_period("M")])
for half, lo, hi in HALVES:
    h = P[(P.day >= lo) & (P.day <= hi)]
    byday = h.groupby("day").open_to_close3.mean().dropna()
    end = byday[byday.index.isin(month_end)]
    other = byday[~byday.index.isin(month_end)]
    s = h[h.day.isin(month_end)].assign(m3=lambda d: (d.low_from_open <= -0.03).astype(float))
    ex = {"m3": "当日-3%の割合%", "oc": "当日引け%", "open_to_close5": "5日目%"}
    add("C1 月末の日に全銘柄", half, s, "open_to_close3", pd.Series(other.mean(), index=end.index), ex,
        diff_t=welch(end, other))

R = pd.DataFrame(rows)


def verdict(name):
    a = R[R["案"] == name].set_index("期間")
    ok = [a.loc[h, "平均%"] > 0 and a.loc[h, "t"] >= 2 and a.loc[h, "差%"] > 0 for h in ("発見用", "確認用")]
    if all(ok):
        return "残った"
    return "消えた" if a.loc["確認用", "平均%"] < 0 else "確認できない"


R["判定"] = R["案"].map(verdict)
pd.set_option("display.width", 300)
print(f"A: 翌日の行がなく除いた件数 {missing} / {len(P)}")
print(R.round(3).to_string(index=False))
R.round(4).to_csv(Path(__file__).with_name("result-v1.csv"), index=False)
