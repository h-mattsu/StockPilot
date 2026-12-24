"""protocol-v1 of docs/analysis/long-term: 12 yardsticks, the top 30 held 12 (and 6) months against the TOPIX ETF.

Run with the analysis venv: python run_v1.py   (STOCKPILOT_ROOT: where data/ is, when run from a worktree)
"""
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(os.environ.get("STOCKPILOT_ROOT", Path(__file__).resolve().parents[3]))
P = pd.read_parquet(ROOT / "data" / "longterm" / "panel.parquet")
P = P[(P.turnover_20d >= 1e8) & (P.days_traded_1y >= 240)].copy()
P.loc[P.v_pbr <= 0, "v_pbr"] = np.nan
P.loc[P.v_forward_per <= 0, "v_forward_per"] = np.nan
TOP = 30
DISCOVERY = ("2018-01-01", "2021-12-31")
CONFIRM = ("2022-01-01", "2099-12-31")

SINGLE = {"G1": ("op_g", 1), "G2": ("ytd_op_g", 1), "G3": ("fc_op_rev_3m", 1), "Q1": ("roe_fy", 1),
          "V1": ("v_pbr", -1), "V2": ("v_forward_per", -1), "V3": ("div_yield", 1), "M1": ("ret_12_1", 1),
          "M2": ("to_52w_high", 1)}
COMBO = {"C1": [("ytd_op_g", 1), ("fc_op_rev_3m", 1), ("v_forward_per", -1)],
         "C2": [("roe_fy", 1), ("eq_ratio", 1), ("v_pbr", -1)],
         "C3": [("ytd_op_g", 1), ("ret_12_1", 1)]}


def score(g, name):
    parts = [SINGLE[name]] if name in SINGLE else COMBO[name]
    cols = [c for c, _ in parts]
    g = g.dropna(subset=cols)
    if len(g) < TOP:
        return None
    s = sum(g[c].rank(pct=True) * (1 if way > 0 else -1) for c, way in parts)
    return g.assign(score=s).nlargest(TOP, "score")


def newey_west_t(x, lag):
    x = np.asarray(x, float)
    x = x[~np.isnan(x)]
    n = len(x)
    if n < 3:
        return np.nan
    e = x - x.mean()
    v = e @ e / n
    for k in range(1, min(lag, n - 1) + 1):
        v += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / n
    return x.mean() / np.sqrt(v / n) if v > 0 else np.nan


rows, picks = [], {}
universe = P.groupby("day").agg(u12=("fwd_12m", "mean"), u6=("fwd_6m", "mean"))
for name in list(SINGLE) + list(COMBO):
    prev = None
    for day, g in P.groupby("day"):
        top = score(g, name)
        if top is None:
            continue
        held = set(top.code)
        change = len(held - prev) / TOP if prev else np.nan
        prev = held
        rows.append(dict(form=name, day=day, r12=top.fwd_12m.mean() if top.fwd_12m.notna().all() else np.nan,
                         m12=top.mkt_12m.iloc[0], r6=top.fwd_6m.mean() if top.fwd_6m.notna().all() else np.nan,
                         m6=top.mkt_6m.iloc[0], crash=(top.worst_12m <= -0.3).mean(), gone=top.delisted_12m.mean(),
                         change=change))
        picks[name, day] = list(top.code)
T = pd.DataFrame(rows).merge(universe, left_on="day", right_index=True)
T["x12"], T["x6"] = T.r12 - T.m12, T.r6 - T.m6
T["xu12"] = T.r12 - T.u12

rep = []
for name in list(SINGLE) + list(COMBO):
    for half, (lo, hi) in (("発見用", DISCOVERY), ("確認用", CONFIRM)):
        h = T[(T.form == name) & (T.day >= lo) & (T.day <= hi)]
        a, b = h.dropna(subset=["x12"]), h.dropna(subset=["x6"])
        rep.append({"物差し": name, "期間": half, "月数12": len(a), "12か月": 100 * a.r12.mean(),
                    "1306": 100 * a.m12.mean(), "1306との差": 100 * a.x12.mean(), "t": newey_west_t(a.x12, 11),
                    "勝った組%": 100 * (a.x12 > 0).mean(), "全銘柄との差": 100 * a.xu12.mean(),
                    "6か月の差": 100 * b.x6.mean(), "t6": newey_west_t(b.x6, 5),
                    "−30%以下%": 100 * a.crash.mean(), "上場廃止%": 100 * a.gone.mean(),
                    "入れ替え%": 100 * h.change.mean()})
R = pd.DataFrame(rep)


def verdict(name):
    a = R[R["物差し"] == name].set_index("期間")
    d, c = a.loc["発見用"], a.loc["確認用"]
    if d["1306との差"] > 0 and d.t >= 3.0 and c["1306との差"] > 0 and c.t >= 2.0:
        return "使える"
    return "使えない" if c["1306との差"] < 0 else "確認できない"


R["判定"] = R["物差し"].map(verdict)
pd.set_option("display.width", 300)
pd.set_option("display.max_columns", 30)
print(R.round(2).to_string(index=False))
R.round(4).to_csv(Path(__file__).with_name("result-v1.csv"), index=False)
u = universe.dropna()
for half, (lo, hi) in (("発見用", DISCOVERY), ("確認用", CONFIRM)):
    x = u[(u.index >= lo) & (u.index <= hi)]
    m = P[(P.day >= lo) & (P.day <= hi)].groupby("day").mkt_12m.first().reindex(x.index)
    print(half, "対象の全銘柄 12か月 %.1f%%、1306 %.1f%%（%d か月）" % (100 * x.u12.mean(), 100 * m.mean(), len(x)))
