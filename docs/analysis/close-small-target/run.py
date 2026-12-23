"""protocol-v1 of docs/analysis/close-small-target: watchlist candidates bought at the close, +0.5% / -3% / 20 sessions.

Run: python run.py <watchlist rows.json>  (the afternoon-entry reproduction: a JSON list of {day, code, ...})
"""
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path("/workspaces/StockPilot")
sys.path.insert(0, str(REPO))
from stockpilot import swing_data  # noqa: E402

TARGET, STOP, LIMIT = 0.005, -0.03, 20
rows = pd.DataFrame(json.load(open(sys.argv[1])))[["day", "code"]].drop_duplicates()
codes = set(rows.code)
sessions, bars, _, _ = swing_data.load(REPO / "data/swing", date(2024, 12, 1), date(2026, 12, 23))
days = [str(d) for d in sessions]
at = {d: i for i, d in enumerate(days)}
ohlc = {}
for i, (day, b) in enumerate(bars()):
    for c in codes:
        x = b.get(c)
        if x and None not in x[:4]:
            ohlc[c, i] = x[:4]

out = []
for day, code in zip(rows.day, rows.code):
    i = at.get(day)
    if i is None or (code, i) not in ohlc:
        continue
    buy = ohlc[code, i][3]
    up, down = buy * (1 + TARGET), buy * (1 + STOP)
    sold = why = None
    held = 0
    last = buy
    for k in range(1, LIMIT + 1):
        j = i + k
        if j >= len(days):
            break
        b = ohlc.get((code, j))
        if b is None:
            continue
        o, h, l, c = b
        held, last = k, c
        if o <= down:
            sold, why = o, "gap_stop"
        elif o >= up:
            sold, why = o, "target"
        elif h >= up and l <= down:
            sold, why = down, "both_stop"
        elif h >= up:
            sold, why = up, "target"
        elif l <= down:
            sold, why = down, "stop"
        if sold is not None:
            break
    if sold is None:
        if i + LIMIT >= len(days):
            continue  # not finished by the data's end
        sold, why = last, "deadline" if held == LIMIT else "no_bars"
    three = ohlc.get((code, i + 3))
    out.append(dict(day=day, code=code, ret=sold / buy - 1, why=why, held=held, first=i, last=i + held,
                    ret3=None if three is None else three[3] / buy - 1))
T = pd.DataFrame(out)
T["day"] = pd.to_datetime(T.day)


def tstat(x):
    x = x.dropna()
    return x.mean() / x.std() * np.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else np.nan


report = []
for half, lo, hi in (("前半", "2024-12-20", "2025-11-30"), ("後半", "2025-12-01", "2026-11-30"), ("全体", "2024-12-20", "2026-11-30")):
    h = T[(T.day >= lo) & (T.day <= hi)]
    byday = h.groupby("day")[["ret", "ret3"]].mean()
    share = h.why.value_counts(normalize=True) * 100
    open_count = np.zeros(len(days))
    for a, b in zip(h["first"], h["last"]):
        open_count[a + 1:b + 1] += 1
    active = open_count[open_count > 0]
    report.append({"期間": half, "件数": len(h), "日数": len(byday), "平均%": byday.ret.mean() * 100, "t": tstat(byday.ret),
                   "勝率%": (h.ret > 0).mean() * 100, "最大の負け%": h.ret.min() * 100,
                   "利確%": share.get("target", 0), "損切り%": share.get("stop", 0) + share.get("both_stop", 0),
                   "うち同じ日に両方%": share.get("both_stop", 0), "窓で割った%": share.get("gap_stop", 0),
                   "期限%": share.get("deadline", 0), "日足なし件": int((h.why == "no_bars").sum()),
                   "負けの平均%": h.ret[h.ret <= 0].mean() * 100, "勝ちの平均%": h.ret[h.ret > 0].mean() * 100,
                   "持った日数_平均": h.held.mean(), "中央値": h.held.median(), "最長": h.held.max(),
                   "同時に持つ_平均": active.mean() if len(active) else 0, "最大": open_count.max(),
                   "参考_3日後の引け%": byday.ret3.mean() * 100})
R = pd.DataFrame(report)
a, b = R.iloc[0], R.iloc[1]
verdict = "使える" if a["平均%"] > 0 and a.t >= 2 and b["平均%"] > 0 and b.t >= 2 else \
    "使えない" if a["平均%"] < 0 or b["平均%"] < 0 else "確認できない"
pd.set_option("display.width", 300)
print(R.round(2).T.to_string())
print("判定:", verdict)
R.round(4).to_csv(Path(__file__).with_name("result-v1.csv"), index=False)
