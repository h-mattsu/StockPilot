"""Shape and profit filter test v1 (protocol-shape-v1.md, fixed before the 2022+ results). Analysis venv; STOCKPILOT_ROOT.
Writes result-shape-v1.csv (one row per rule and month end)."""
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(os.environ.get("STOCKPILOT_ROOT", Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from stockpilot import swing_data  # noqa: E402

sessions, bars, _, _ = swing_data.load(ROOT / "data" / "swing")
C = pd.DataFrame({pd.Timestamp(d): {c: b[3] for c, b in rows.items() if b and b[3]} for d, rows in bars()}).T.sort_index()
C = C.drop(pd.Timestamp("2020-10-01"), errors="ignore")
m5, m65 = C.rolling(5).mean(), C.rolling(65).mean()
P = pd.read_parquet(ROOT / "data" / "longterm" / "panel.parquet")
P["day"] = pd.to_datetime(P.day)


def candidates(U):
    U = U[(U.turnover_20d >= 1e8) & (U.days_traded_1y >= 240)].copy()
    U["yield"] = np.where(U.fc_eps > 0, U.fc_div / U.fc_eps / U.v_forward_per, np.nan)
    U["payout"] = np.where(U.fc_eps > 0, U.fc_div / U.fc_eps, np.nan)
    return U[(U.v_market_cap >= 100_000) & (U.payout <= 0.7) & (U.eq_ratio >= 0.4) & (U.roe_fy >= 0.08)
             & (U.v_forward_per > 0) & (U.v_forward_per <= 15) & (U.fc_op_g > -0.05) & (U["yield"] >= 0.03)]


rows = []
for day in sorted(P.day.unique()):
    if day > pd.Timestamp("2025-11-30") or day not in C.index:
        continue
    U = candidates(P[P.day == day]).set_index("code")
    if U.empty:
        continue
    i = C.index.get_loc(day)
    c = U.index
    d_up = m5.iloc[i][c] > m5.iloc[i - 5][c]
    w_up = m65.iloc[i][c] > m65.iloc[i - 20][c]
    s_now = m65.iloc[i][c] / m65.iloc[i - 20][c] - 1
    s_prev = m65.iloc[i - 20][c] / m65.iloc[i - 40][c] - 1
    growth = (U.fc_op_g > 0) & (U.ytd_op_g > 0)
    flat = (s_prev <= -0.01) & (s_now > -0.01) & (s_now <= 0.01)
    rel = U.fwd_12m - U.mkt_12m
    rules = {"C0": pd.Series(True, index=c), "A": d_up & w_up & growth, "B": flat & growth, "A′": d_up & w_up, "B′": flat}
    for name, sel in rules.items():
        sel = sel.fillna(False)
        if sel.any():
            rows.append(dict(day=day, rule=name, n=int(sel.sum()), rel=float(rel[sel].mean()), fwd=float(U.fwd_12m[sel].mean()),
                             mkt=float(U.mkt_12m.iloc[0]), worst=float(U.worst_12m[sel].median()),
                             codes=" ".join(sorted(s[:4] for s in sel[sel].index))))
R = pd.DataFrame(rows)
R.to_csv(Path(__file__).with_name("result-shape-v1.csv"), index=False)


def report(lo, hi, label):
    X = R[(R.day >= lo) & (R.day <= hi)]
    base = X[X.rule == "C0"].set_index("day").rel
    print(f"\n## {label}（{X.day.min():%Y-%m}〜{X.day.max():%Y-%m}、C0 の月 {len(base)}）")
    out = []
    for name in ["C0", "A", "B", "A′", "B′"]:
        x = X[X.rule == name].set_index("day")
        if x.empty:
            out.append(dict(rule=name, months=0)); continue
        vs = x.rel - base.reindex(x.index)
        yrs = vs.groupby(vs.index.year).mean()
        out.append(dict(rule=name, months=len(x), names_avg=round(x.n.mean(), 1), rel=x.rel.mean(), vs_C0=vs.mean(),
                        beat_1306=(x.rel > 0).mean(), worst_med=x.worst.median(),
                        **{f"vsC0_{y}": v for y, v in yrs.items()}, **{f"rel_{y}": v for y, v in x.rel.groupby(x.index.year).mean().items()}))
    T = pd.DataFrame(out).set_index("rule")
    print(T.round(3).T.to_string())
    return T


report(pd.Timestamp("2017-01-01"), pd.Timestamp("2021-12-31"), "参考 2017〜2021")
T = report(pd.Timestamp("2022-01-01"), pd.Timestamp("2025-11-30"), "確認用 2022〜2025")
for name in ["A", "B"]:
    t = T.loc[name]
    yrs = [t.get(f"vsC0_{y}") for y in (2022, 2023, 2024, 2025)]
    ok = [t.months >= 24, t.rel > 0, t.vs_C0 >= 0.02, sum(1 for v in yrs if v is not None and not pd.isna(v) and v > 0) >= 3]
    print(name, ok, "条件を満たした" if all(ok) else "使えない")
