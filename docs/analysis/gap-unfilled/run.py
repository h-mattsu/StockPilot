"""protocol-v1 of docs/analysis/gap-unfilled: G1-G7.

Run with pandas (data under /workspaces/StockPilot/data): python run.py > result tables
"""
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path("/workspaces/StockPilot/data")
cols = ["day", "code", "market", "price", "dist_sma60", "fop_growth", "fop_last_revision", "gap", "oc", "cc",
        "low_from_open", "open_to_close3", "open_to_close5"]
ALL = pd.read_parquet(DATA / "downday/panel.parquet", columns=cols)
M = pd.read_parquet(DATA / "downday/market_days.parquet", columns=["day", "topix_gap"])
sessions = sorted(ALL.day.unique())
prev_session = dict(zip(sessions[1:], sessions[:-1]))
eligible = ALL.market.isin(["0101", "0111"]) & (ALL.price * 100 <= 500_000)
P = ALL[eligible].copy()
base = P.groupby("day").open_to_close3.mean().rename("base")

# E's row of the same code (from the whole panel), and E's median gap over the eligible stocks
E = ALL[["day", "code", "gap", "oc", "cc"]].rename(columns={"day": "E", "gap": "gap_E", "oc": "oc_E", "cc": "cc_E"})
med = P.groupby("day").gap.median().rename("med_gap_E")
P["E"] = P.day.map(prev_session)
before = len(P)
D = P.dropna(subset=["E"]).merge(E, on=["E", "code"], how="inner")
dropped = before - len(D)
D = D.merge(med, left_on="E", right_index=True, how="left")
D = D.merge(M.rename(columns={"day": "E", "topix_gap": "topix_gap_E"}), on="E", how="left")

good = (D.fop_growth > 0) & (D.fop_last_revision >= 0)
G1 = D[good & (D.gap_E <= -0.01) & (D.cc_E < 0)]
V = {"G1 安く始まり届かず×業績好調": G1,
     "G2 G1のうち日中は戻した": G1[G1.oc_E > 0],
     "G3 G1のうち日中も下げた": G1[G1.oc_E <= 0],
     "G4 G1のうちその銘柄だけ安く始まった": G1[G1.gap_E - G1.med_gap_E <= -0.01],
     "G5 G1のうち相場全体が安く始まった日": G1[G1.topix_gap_E <= -0.01],
     "G6 G1のうち寄り-3%以下": G1[G1.gap_E <= -0.03],
     "G7 G1のうち60日平均より上": G1[G1.dist_sma60 > 0]}

HALVES = [("発見用", "2016-12-01", "2023-12-31", 2.7), ("確認用", "2024-01-01", "2026-12-31", 2.0)]


def tstat(x):
    x = x.dropna()
    return (x.mean() / x.std() * np.sqrt(len(x))) if len(x) > 2 and x.std() > 0 else np.nan


rows = []
for name, d in V.items():
    d = d.merge(base, left_on="day", right_index=True)
    for half, lo, hi, need in HALVES:
        h = d[(d.day >= lo) & (d.day <= hi)]
        byday = h.groupby("day")[["oc", "open_to_close3", "open_to_close5", "base"]].mean()
        diff = byday.open_to_close3 - byday.base
        rows.append({"形": name, "期間": half, "件数": len(h), "日数": len(byday),
                     "3日目_平均%": byday.open_to_close3.mean() * 100, "3日目_t": tstat(byday.open_to_close3),
                     "勝率%": (h.open_to_close3.dropna() > 0).mean() * 100,
                     "平均との差%": diff.mean() * 100, "差_t": tstat(diff),
                     "当日-3%%": (h.low_from_open <= -0.03).mean() * 100,
                     "当日引け%": byday.oc.mean() * 100, "5日目%": byday.open_to_close5.mean() * 100, "必要t": need})
R = pd.DataFrame(rows)


def verdict(name):
    a = R[R["形"] == name].set_index("期間")
    ok = [a.loc[h, "3日目_平均%"] > 0 and a.loc[h, "3日目_t"] >= a.loc[h, "必要t"] and a.loc[h, "平均との差%"] > 0
          for h in ("発見用", "確認用")]
    if all(ok):
        return "残った"
    return "消えた" if a.loc["確認用", "3日目_平均%"] < 0 else "確認できない"


R["判定"] = R["形"].map(verdict)
pd.set_option("display.width", 300)
print(f"E の行がなく除いた件数 {dropped} / {before}")
print(R.round(2).to_string(index=False))
R.round(4).to_csv(Path(__file__).with_name("result-v1.csv"), index=False)
