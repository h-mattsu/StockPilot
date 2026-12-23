"""protocol-v1 of docs/analysis/gap-up-close: H1-H6, bought at the close of a day that opened higher.

Run with pandas: python run.py [watchlist rows.json] > result tables
(the watchlist candidates are the afternoon-entry reproduction: a JSON list of {day, code, ...})
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path("/workspaces/StockPilot/data")
cols = ["day", "code", "market", "price", "gap", "oc", "cc", "fwd1", "fwd3"]
ALL = pd.read_parquet(DATA / "downday/panel.parquet", columns=cols)
sessions = sorted(ALL.day.unique())
prev_of = dict(zip(sessions[1:], sessions[:-1]))
nxt = ALL[["day", "code", "oc"]].rename(columns={"oc": "oc_next"})
nxt["day"] = nxt.day.map(prev_of)
ALL = ALL.merge(nxt.dropna(subset=["day"]), on=["day", "code"], how="left")
ALL["night"] = (1 + ALL.fwd1) / (1 + ALL.oc_next) - 1
P = ALL[ALL.market.isin(["0101", "0111"]) & (ALL.price * 100 <= 500_000)].copy()
base = P.groupby("day").fwd3.mean().rename("base")


def shapes(d):
    up = d.gap > 0
    big = up & (d.gap >= 0.01)
    small = up & (d.gap < 0.01)
    held = d.oc >= 0           # close >= open
    gave_all = d.cc <= 0       # close <= the last close
    return {"H1 寄り+1%以上・引け≧寄り": big & held,
            "H2 寄り+1%以上・寄り＞引け＞前日終値": big & ~held & ~gave_all,
            "H3 寄り+1%以上・引け≦前日終値": big & gave_all,
            "H4 寄り0〜1%・引け≧寄り": small & held,
            "H5 寄り0〜1%・引け≦前日終値": small & gave_all,
            "H6 寄り+3%以上": up & (d.gap >= 0.03)}


def tstat(x):
    x = x.dropna()
    return (x.mean() / x.std() * np.sqrt(len(x))) if len(x) > 2 and x.std() > 0 else np.nan


def table(U, halves, who):
    U = U.dropna(subset=["fwd3"]).merge(base, left_on="day", right_index=True)
    out = []
    for name, mask in shapes(U).items():
        d = U[mask]
        for half, lo, hi, need in halves:
            h = d[(d.day >= lo) & (d.day <= hi)]
            byday = h.groupby("day")[["fwd3", "fwd1", "night", "base"]].mean()
            diff = byday.fwd3 - byday.base
            out.append({"対象": who, "形": name, "期間": half, "件数": len(h), "日数": len(byday),
                        "3日後_平均%": byday.fwd3.mean() * 100, "3日後_t": tstat(byday.fwd3),
                        "勝率%": (h.fwd3 > 0).mean() * 100, "平均との差%": diff.mean() * 100, "差_t": tstat(diff),
                        "3日後-3%以下%": (h.fwd3 <= -0.03).mean() * 100,
                        "翌日寄り%": byday.night.mean() * 100, "翌日引け%": byday.fwd1.mean() * 100, "必要t": need})
    return out


rows = table(P, [("発見用", "2016-12-01", "2023-12-31", 2.7), ("確認用", "2024-01-01", "2026-12-31", 2.0)], "上位1,000")
if len(sys.argv) > 1:
    wl = pd.DataFrame(json.load(open(sys.argv[1])))[["day", "code"]].drop_duplicates()
    wl["day"] = pd.to_datetime(wl.day)
    W = wl.merge(ALL, on=["day", "code"])
    print(f"監視リストの候補 {len(wl)} 件のうち panel にある {len(W)} 件", file=sys.stderr)
    rows += table(W, [("前半", "2024-12-20", "2025-11-30", 2.7), ("後半", "2025-12-01", "2026-11-30", 2.0)], "監視リスト")
R = pd.DataFrame(rows)


def verdict(who, name):
    a = R[(R["対象"] == who) & (R["形"] == name)].set_index("期間")
    first, second = a.index[0], a.index[1]
    ok = [a.loc[h, "3日後_平均%"] > 0 and a.loc[h, "3日後_t"] >= a.loc[h, "必要t"] and a.loc[h, "平均との差%"] > 0
          for h in (first, second)]
    if all(ok):
        return "引けで買ってよい"
    if a.loc[first, "差_t"] <= -a.loc[first, "必要t"] and a.loc[second, "差_t"] <= -a.loc[second, "必要t"]:
        return "避ける"
    return "消えた" if a.loc[second, "3日後_平均%"] < 0 else "確認できない"


R["判定"] = [verdict(w, n) for w, n in zip(R["対象"], R["形"])]
pd.set_option("display.width", 300)
print(R.round(2).to_string(index=False))
R.round(4).to_csv(Path(__file__).with_name("result-v1.csv"), index=False)
