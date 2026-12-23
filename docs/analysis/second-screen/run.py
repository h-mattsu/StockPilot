"""protocol-v1 of docs/analysis/second-screen: the five variants (1, 2a, 2b, 3a, 3b).

Run with pandas (data under /workspaces/StockPilot/data): python run.py > result tables
"""
import gzip
import json
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path("/workspaces/StockPilot/data")
cols = ["day", "code", "market", "price", "ret1", "dist_sma60", "beta_spx250", "fop_growth", "fop_last_revision",
        "gap", "oc", "cc", "low_from_open", "open_to_close3", "open_to_close5"]
P = pd.read_parquet(DATA / "downday/panel.parquet", columns=cols)
M = pd.read_parquet(DATA / "downday/market_days.parquet", columns=["day", "spx_since_prev", "djia_since_prev"])
P = P[P.market.isin(["0101", "0111"]) & (P.price * 100 <= 500_000)].copy()
sessions = sorted(P.day.unique())
prev_session = dict(zip(sessions[1:], sessions[:-1]))
base = P.groupby("day")[["oc", "open_to_close3", "open_to_close5"]].mean().add_prefix("base_")


# ---------- disclosures ----------
def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return np.nan


last_fc, events, disc = {}, [], set()
for path in sorted((DATA / "supply/fins_summary").glob("*.json.gz")):
    with gzip.open(path, "rt") as f:
        docs = json.load(f)
    for d in sorted(docs, key=lambda r: (r["DiscDate"], r.get("DiscTime") or "")):
        code = d["Code"]
        disc.add((code, d["DiscDate"]))
        fy = d.get("CurPerType") == "FY"
        fc, target = (num(d.get("NxFOP")), d.get("NxtFYSt")) if fy else (num(d.get("FOP")), d.get("CurFYSt"))
        if np.isnan(fc) or not target:
            continue
        old = last_fc.get((code, target))
        if old is not None and old > 0 and fc / old - 1 >= 0.05:
            events.append(dict(code=code, disc_date=pd.Timestamp(d["DiscDate"]), change=fc / old - 1))
        last_fc[(code, target)] = fc
E2 = pd.DataFrame(events)
idx = pd.DatetimeIndex(sessions)
E2["day"] = [idx[idx.searchsorted(t, side="right")] if idx.searchsorted(t, side="right") < len(idx) else pd.NaT
             for t in E2.disc_date]
E2 = E2.dropna(subset=["day"]).drop_duplicates(["code", "day"])

# ---------- variants ----------
V = {}
us = M[(M.spx_since_prev <= -0.011) & (M.djia_since_prev <= -0.010)].day
q = P[P.day.isin(us)].dropna(subset=["beta_spx250"])
V["1 米国全体の下げ×米国連動上位20%"] = q[q.beta_spx250 >= q.groupby("day").beta_spx250.transform(lambda s: s.quantile(0.8))]

s2 = P.merge(E2[["code", "day", "change"]], on=["code", "day"])
V["2a 予想+5%以上の上方修正の翌日"] = s2
V["2b 2aのうち寄り+3%以下"] = s2[s2.gap <= 0.03]

P["E"] = P.day.map(prev_session)
med = P.groupby("day").cc.median().rename("med_E")
s3 = P.merge(med, left_on="E", right_index=True)
s3 = s3[(s3.ret1 <= -0.05) & (s3.ret1 - s3.med_E <= -0.04) & (s3.fop_growth > 0) & (s3.fop_last_revision >= 0)]
s3 = s3.assign(E_prev=s3.E.map(prev_session)).dropna(subset=["E_prev"])


def no_disclosure(r):
    for t in pd.date_range(r.E_prev, r.E):
        if (r.code, f"{t:%Y-%m-%d}") in disc:
            return False
    return True


s3 = s3[s3.apply(no_disclosure, axis=1)]
V["3a 業績良×開示なしの急落の翌日"] = s3
erow = P[["day", "code", "dist_sma60"]].rename(columns={"day": "E", "dist_sma60": "dist60_beforeE"})
s3b = s3.merge(erow, on=["E", "code"])
V["3b 3aのうち下げる前に60日平均より上"] = s3b[s3b.dist60_beforeE > 0]

# ---------- stats ----------
HALVES = [("発見用", "2016-12-01", "2023-12-31"), ("確認用", "2024-01-01", "2026-12-31")]


def tstat(x):
    x = x.dropna()
    return (x.mean() / x.std() * np.sqrt(len(x))) if len(x) > 2 and x.std() > 0 else np.nan


rows = []
for name, d in V.items():
    d = d.merge(base, left_on="day", right_index=True)
    for half, lo, hi in HALVES:
        h = d[(d.day >= lo) & (d.day <= hi)]
        byday = h.groupby("day")[["oc", "open_to_close3", "open_to_close5", "base_open_to_close3"]].mean()
        diff = byday.open_to_close3 - byday.base_open_to_close3
        rows.append({"案": name, "期間": half, "件数": len(h), "日数": len(byday),
                     "3日目_平均%": byday.open_to_close3.mean() * 100, "3日目_t": tstat(byday.open_to_close3),
                     "勝率%": (h.open_to_close3 > 0).mean() * 100,
                     "平均との差%": diff.mean() * 100, "差_t": tstat(diff),
                     "当日-3%%": (h.low_from_open <= -0.03).mean() * 100,
                     "当日引け%": byday.oc.mean() * 100, "5日目%": byday.open_to_close5.mean() * 100})
R = pd.DataFrame(rows)


def verdict(name):
    a = R[R["案"] == name].set_index("期間")
    ok = [a.loc[h, "3日目_平均%"] > 0 and a.loc[h, "3日目_t"] >= 2 and a.loc[h, "平均との差%"] > 0 for h in ("発見用", "確認用")]
    if all(ok):
        return "残った"
    return "消えた" if a.loc["確認用", "3日目_平均%"] < 0 else "確認できない"


R["判定"] = R["案"].map(verdict)
pd.set_option("display.width", 250)
print(R.round(2).to_string(index=False))
R.round(4).to_csv(Path(__file__).with_name("result-v1.csv"), index=False)
