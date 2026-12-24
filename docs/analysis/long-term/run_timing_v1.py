"""protocol-timing-v1 of docs/analysis/long-term: hold the TOPIX ETF or wait in cash, decided at each month end.

Run with the analysis venv: python run_timing_v1.py   (STOCKPILOT_ROOT: where data/ is, when run from a worktree)
"""
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

CODE = Path(__file__).resolve().parents[3]
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", CODE))
sys.path.insert(0, str(CODE))
from stockpilot import swing_data  # noqa: E402

HALTED = {date(2020, 10, 1)}
sessions, bars, _, _ = swing_data.load(ROOT / "data" / "swing")
days, op, cl = [], [], []
for d, b in bars():
    if d in HALTED or "13060" not in b:
        continue
    days.append(pd.Timestamp(d))
    op.append(b["13060"][0])
    cl.append(b["13060"][3])
op, cl = np.array(op, float), np.array(cl, float)
ends = sorted({(d.year, d.month): i for i, d in enumerate(days)}.values())

P = pd.read_parquet(ROOT / "data" / "longterm" / "panel.parquet",
                    columns=["day", "turnover_20d", "days_traded_1y", "px_ma52w", "fc_op_rev_3m"])
P = P[(P.turnover_20d >= 1e8) & (P.days_traded_1y >= 240)]
breadth = P.groupby("day").px_ma52w.apply(lambda s: (s.dropna() > 0).mean() if s.notna().any() else np.nan)
revisions = P.groupby("day").fc_op_rev_3m.apply(lambda s: (s > 0).sum() - (s < 0).sum() if s.notna().any() else np.nan)

spx = pd.read_csv(ROOT / "data" / "us" / "SPX_History.csv")
spx["DATE"] = pd.to_datetime(spx.DATE, format="%m/%d/%Y")
spx = spx.set_index("DATE").SPX.sort_index()


def spx_above(day):
    s = spx[spx.index < day]
    return s.iloc[-1] > s.iloc[-210:].mean() if len(s) >= 210 else np.nan


def signals(i):
    d = days[i]
    return {"T0": True,
            "T1": cl[i] > cl[i - 209:i + 1].mean() if i >= 209 else np.nan,
            "T2": cl[i] / cl[i - 252] - 1 > 0 if i >= 252 else np.nan,
            "T3": breadth.get(d, np.nan) >= 0.5 if not np.isnan(breadth.get(d, np.nan)) else np.nan,
            "T4": revisions.get(d, np.nan) >= 0 if not np.isnan(revisions.get(d, np.nan)) else np.nan,
            "T5": spx_above(d)}


RULES = ["T0", "T1", "T2", "T3", "T4", "T5"]
HALVES = {"発見用": ("2018-01-01", "2021-12-31"), "確認用": ("2022-01-01", "2026-10-31")}
FIRST, LAST = pd.Timestamp("2018-01-01"), pd.Timestamp("2026-10-31")
decide = [k for k, i in enumerate(ends) if FIRST <= days[i] <= LAST]
SIG = {k: signals(ends[k]) for k in decide}


def run(rule, ks):
    """Month-boundary equity (one value per decision plus the end), the daily path, months held, switches."""
    eq, path, held, switches, prev = [1.0], [1.0], 0, 0, None
    for k in ks:
        a, b = ends[k] + 1, ends[k + 1] + 1
        on = bool(SIG[k][rule])
        if prev is not None and on != prev:
            switches += 1
        prev = on
        e = eq[-1]
        if on:
            held += 1
            path += list(e * cl[a:b] / op[a])
            eq.append(e * op[b] / op[a])
        else:
            path += [e] * (b - a)
            eq.append(e)
        path.append(eq[-1])
    return np.array(eq), np.array(path), held, switches


def max_dd(path):
    return float(np.min(path / np.maximum.accumulate(path) - 1))


# 12-month windows from the continuous curve over the whole span, assigned to the half of their first month
all_ks = decide
eq_all = {r: run(r, all_ks)[0] for r in RULES}
start_day = [days[ends[k]] for k in all_ks]

rows = []
for rule in RULES:
    for half, (lo, hi) in HALVES.items():
        ks = [k for k in decide if pd.Timestamp(lo) <= days[ends[k]] <= pd.Timestamp(hi)]
        eq, path, held, sw = run(rule, ks)
        years = len(ks) / 12
        e = eq_all[rule]
        w = [e[j + 12] / e[j] - 1 for j in range(len(all_ks)) if j + 12 < len(e)
             and pd.Timestamp(lo) <= start_day[j] <= pd.Timestamp(hi)]
        missing = sum(1 for k in ks if isinstance(SIG[k][rule], float) and np.isnan(SIG[k][rule]))
        rows.append({"ルール": rule, "期間": half, "月数": len(ks), "年率%": 100 * (eq[-1] ** (1 / years) - 1),
                     "最大の下げ%": 100 * max_dd(path), "12か月がマイナス%": 100 * np.mean(np.array(w) < 0),
                     "一番悪い12か月%": 100 * min(w), "12か月の数": len(w), "持った月%": 100 * held / len(ks),
                     "切り替え": sw, "値がない月": missing})
R = pd.DataFrame(rows)


def verdict(rule):
    if rule == "T0":
        return "基準"
    ok = True
    for half in HALVES:
        a = R[(R["ルール"] == rule) & (R["期間"] == half)].iloc[0]
        b = R[(R["ルール"] == "T0") & (R["期間"] == half)].iloc[0]
        ok &= a["最大の下げ%"] >= b["最大の下げ%"] + 5
        ok &= a["12か月がマイナス%"] <= b["12か月がマイナス%"]
        ok &= a["年率%"] - b["年率%"] >= -2
    return "条件を満たした（偶然と区別できない）" if ok else "条件を満たさない"


R["判定"] = R["ルール"].map(verdict)
pd.set_option("display.width", 250)
print(R.round(1).to_string(index=False))
R.round(3).to_csv(Path(__file__).with_name("result-timing-v1.csv"), index=False)
months = pd.DataFrame({r: [bool(SIG[k][r]) for k in decide] for r in RULES[1:]},
                      index=[days[ends[k]].strftime("%Y-%m") for k in decide])
print("現金で待った月（ルールごと）")
for r in RULES[1:]:
    print(r, " ".join(m for m, on in months[r].items() if not on))
