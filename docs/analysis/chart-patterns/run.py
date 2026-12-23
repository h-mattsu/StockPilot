"""protocol-v1 of docs/analysis/chart-patterns: the eight patterns, bought at the next open.

The pattern rules are read from examples.py (its ``sma`` and ``patterns`` functions, unchanged).
Run with pandas (data under /workspaces/StockPilot/data): python run.py > result tables
"""
import ast
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
REPO = Path("/workspaces/StockPilot")
sys.path.insert(0, str(REPO))
from stockpilot import swing_data  # noqa: E402

tree = ast.parse((HERE / "examples.py").read_text())
code = ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("sma", "patterns")], [])
space = {"np": np}
exec(compile(code, "examples.py", "exec"), space)
patterns = space["patterns"]
NAMES = {"hammer": "長い下ヒゲ", "engulf": "陽の包み線", "double_bottom": "ダブルボトム", "pullback": "25日線の押し目",
         "climax": "大商いの投げ", "rejected": "戻り売り", "breakdown": "安値割れ", "heavy_red": "出来高を伴う大陰線"}
DOWN = {"rejected", "breakdown", "heavy_red"}

# ---------- panel: universe, outcome and the same day's average ----------
cols = ["day", "code", "market", "price", "oc", "low_from_open", "open_to_close3", "open_to_close5"]
P = pd.read_parquet(REPO / "data/downday/panel.parquet", columns=cols)
P = P[P.market.isin(["0101", "0111"]) & (P.price * 100 <= 500_000)]
base = P.groupby("day").open_to_close3.mean().rename("base")
wanted = set(zip(P.code, P.day))

# ---------- bars ----------
sessions, bars, _, _ = swing_data.load(REPO / "data/swing")
days = list(sessions)
n = len(days)
index = {}
store = {}
for i, (day, rows) in enumerate(bars()):
    for c, b in rows.items():
        if b[0] is None or b[3] is None:
            continue
        a = store.get(c)
        if a is None:
            a = store[c] = np.full((n, 5), np.nan, dtype=np.float64)
        a[i] = [np.nan if v is None else v for v in b[:5]]
print("bars", len(store), "codes", n, "sessions", file=sys.stderr)

stamp = [pd.Timestamp(d) for d in days]
hits = []
for c, a in store.items():
    with np.errstate(all="ignore"):
        found = patterns(a)
    for name, flag in found.items():
        for t in np.nonzero(np.nan_to_num(flag).astype(bool))[0]:
            if t + 1 < n and (c, stamp[t + 1]) in wanted:
                hits.append((name, c, stamp[t + 1]))
H = pd.DataFrame(hits, columns=["pattern", "code", "day"]).merge(P, on=["code", "day"]).merge(base, left_on="day",
                                                                                              right_index=True)

HALVES = [("発見用", "2016-12-01", "2023-12-31", 2.7), ("確認用", "2024-01-01", "2026-12-31", 2.0)]


def tstat(x):
    x = x.dropna()
    return (x.mean() / x.std() * np.sqrt(len(x))) if len(x) > 2 and x.std() > 0 else np.nan


rows = []
for name in NAMES:
    d = H[H.pattern == name]
    for half, lo, hi, need in HALVES:
        h = d[(d.day >= lo) & (d.day <= hi)]
        byday = h.groupby("day")[["oc", "open_to_close3", "open_to_close5", "base"]].mean()
        diff = byday.open_to_close3 - byday.base
        rows.append({"形": f"{name} {NAMES[name]}", "向き": "下がる" if name in DOWN else "上がる", "期間": half,
                     "件数": len(h), "日数": len(byday),
                     "3日目_平均%": byday.open_to_close3.mean() * 100, "3日目_t": tstat(byday.open_to_close3),
                     "勝率%": (h.open_to_close3.dropna() > 0).mean() * 100,
                     "平均との差%": diff.mean() * 100, "差_t": tstat(diff),
                     "当日-3%%": (h.low_from_open <= -0.03).mean() * 100,
                     "当日引け%": byday.oc.mean() * 100, "5日目%": byday.open_to_close5.mean() * 100, "必要t": need})
R = pd.DataFrame(rows)


def verdict(name):
    a = R[R["形"] == name].set_index("期間")
    if a["向き"].iloc[0] == "上がる":
        ok = [a.loc[h, "3日目_平均%"] > 0 and a.loc[h, "3日目_t"] >= a.loc[h, "必要t"] and a.loc[h, "平均との差%"] > 0
              for h in ("発見用", "確認用")]
        if all(ok):
            return "図のとおり"
        return "消えた" if a.loc["確認用", "3日目_平均%"] < 0 else "確認できない"
    ok = [a.loc[h, "平均との差%"] < 0 and a.loc[h, "差_t"] <= -a.loc[h, "必要t"] for h in ("発見用", "確認用")]
    if all(ok):
        return "図のとおり（避ける側）"
    return "逆（戻る側）" if a.loc["確認用", "平均との差%"] > 0 else "確認できない"


R["判定"] = R["形"].map(verdict)
pd.set_option("display.width", 300)
print(R.round(2).to_string(index=False))
R.round(4).to_csv(HERE / "result-v1.csv", index=False)
