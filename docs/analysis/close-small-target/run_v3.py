"""protocol-v3 of docs/analysis/close-small-target: V1, and V1 split by the past share of reaching the sell price (W1, W0).

Run: python run_v3.py <rows 2017-12..2024-12.json> <rows 2024-12..2026-11.json (v1, reference)>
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

TARGET, LIMIT = 0.005, 20
rows = pd.concat([pd.DataFrame(json.load(open(p)))[["day", "code"]] for p in sys.argv[1:3]]).drop_duplicates()
codes = set(rows.code)
M = pd.read_parquet(REPO / "data/downday/market_days.parquet", columns=["day", "topix_cc", "spx_since_prev",
                                                                         "djia_since_prev"])
M["day"] = M.day.dt.strftime("%Y-%m-%d")
topix = dict(zip(M.day, M.topix_cc))
us_down = set(M.day[(M.spx_since_prev <= -0.011) & (M.djia_since_prev <= -0.010)])

sessions, bars, _, _ = swing_data.load(REPO / "data/swing", date(2017, 6, 1), date(2026, 12, 23))
days = [str(d) for d in sessions]
at = {d: i for i, d in enumerate(days)}
ohlc = {}
for i, (day, b) in enumerate(bars()):
    for c in codes:
        x = b.get(c)
        if x and None not in x[:4]:
            ohlc[c, i] = x[:4]


def trade(i, code, stop, morning=None, target=TARGET, limit=LIMIT):
    """(return, why, sessions held, last index) of one purchase at the close of session i; None if unfinished."""
    buy = ohlc[code, i][3]
    up, down = buy * (1 + target), buy * (1 + stop)
    held, last = 0, buy
    for k in range(1, limit + 1):
        j = i + k
        if j >= len(days):
            return None
        b = ohlc.get((code, j))
        if b is None:
            continue
        o, h, l, c = b
        held, last = k, c
        if days[j] in us_down and morning == "sell_open":
            return o / buy - 1, "us_open", k, j
        if days[j] in us_down and morning == "no_open_stop":
            if o >= up:
                return o / buy - 1, "target", k, j
            if h >= up and o > down:  # the target is reached after the open; the stop waits for the close
                return up / buy - 1, "target", k, j
            if c <= down:
                return c / buy - 1, "us_close_stop", k, j
            continue
        if o <= down:
            return o / buy - 1, "gap_stop", k, j
        if o >= up:
            return o / buy - 1, "target", k, j
        if h >= up and l <= down:
            return down / buy - 1, "both_stop", k, j
        if h >= up:
            return up / buy - 1, "target", k, j
        if l <= down:
            return down / buy - 1, "stop", k, j
    if held < limit:
        return last / buy - 1, "no_bars", held, i + held
    return last / buy - 1, "deadline", held, i + held


def history(code, i, n):
    return [ohlc.get((code, j)) for j in range(max(0, i - n + 1), i + 1)]


def day_range(code, i):
    h = [b for b in history(code, i, 20) if b]
    return sum((b[1] - b[2]) / b[3] for b in h) / len(h) if len(h) == 20 else None


def median_gap(code, i):
    gaps = []
    for j in range(max(1, i - 59), i + 1):
        a, b = ohlc.get((code, j - 1)), ohlc.get((code, j))
        if a and b and b[0] / a[3] - 1 > 0:
            gaps.append(b[0] / a[3] - 1)
    return float(np.median(gaps)) if gaps else None


def calm_ones(day, picks):
    """V1/V2: the stocks of the day's candidates that fell 0..2%, on a day TOPIX is above -1%, with a daily range
    at most the median of all the day's candidates."""
    i = at[day]
    if not topix.get(day, np.nan) > -0.01:
        return set()
    ranges = {c: day_range(c, i) for c in picks if (c, i) in ohlc}
    known = [r for r in ranges.values() if r is not None]
    if not known:
        return set()
    cut = float(np.median(known))
    out = set()
    for c, r in ranges.items():
        prev = ohlc.get((c, i - 1))
        if r is None or prev is None or r > cut:
            continue
        move = ohlc[c, i][3] / prev[3] - 1
        if -0.02 <= move <= 0:
            out.add(c)
    return out




def past_reach(code, i, m):
    """Share of the 60 pairs (j, j+1), j = i-60..i-1, whose next high reached close_j * (1 + m); None under 50 pairs."""
    hits = [ohlc[code, j + 1][1] >= ohlc[code, j][3] * (1 + m) for j in range(i - 60, i)
            if (code, j) in ohlc and (code, j + 1) in ohlc]
    return sum(hits) / len(hits) if len(hits) >= 50 else None


CALM = {d: calm_ones(d, set(g.code)) for d, g in rows.groupby("day") if d in at}
REACH, CUT = {}, {}
for day, g in rows.groupby("day"):
    i = at.get(day)
    if i is None:
        continue
    vals = []
    for c in set(g.code):
        if (c, i) not in ohlc:
            continue
        m = median_gap(c, i)
        r = past_reach(c, i, m) if m is not None else None
        if r is not None:
            REACH[day, c] = r
            vals.append(r)
    if vals:
        CUT[day] = float(np.median(vals))

out = []
for day, code in zip(rows.day, rows.code):
    i = at.get(day)
    if i is None or (code, i) not in ohlc or code not in CALM.get(day, ()):
        continue
    m = median_gap(code, i)
    if m is None:
        continue
    r = trade(i, code, -0.03, None, m, LIMIT)
    if r is None:
        continue
    nxt = next((ohlc[code, j] for j in range(i + 1, min(i + LIMIT, len(days) - 1) + 1) if (code, j) in ohlc), None)
    reached = nxt is not None and nxt[1] >= ohlc[code, i][3] * (1 + m)
    base = dict(day=day, code=code, ret=r[0], why=r[1], held=r[2], first=i, last=r[3], reach1=reached)
    out.append(dict(base, form="V1"))
    pr, cut = REACH.get((day, code)), CUT.get(day)
    if pr is not None and cut is not None:
        out.append(dict(base, form="W1" if pr >= cut else "W0"))
T = pd.DataFrame(out)
T["day"] = pd.to_datetime(T.day)
HALVES = [("発見用", "2017-12-01", "2021-12-31", 2.8), ("確認用", "2022-01-01", "2024-12-19", 2.0),
          ("参考(v1の期間)", "2024-12-20", "2026-11-30", None)]


def tstat(x):
    x = x.dropna()
    return x.mean() / x.std() * np.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else np.nan


rep = []
for name in ("V1", "W1", "W0"):
    for half, lo, hi, need in HALVES:
        h = T[(T.form == name) & (T.day >= lo) & (T.day <= hi)]
        byday = h.groupby("day").ret.mean()
        share = h.why.value_counts(normalize=True) * 100
        count = np.zeros(len(days) + LIMIT + 2)
        for a, b in zip(h["first"], h["last"]):
            count[a + 1:b + 1] += 1
        active = count[count > 0]
        rep.append({"形": name, "期間": half, "件数": len(h), "日数": len(byday), "平均%": byday.mean() * 100,
                    "t": tstat(byday), "勝率%": (h.ret > 0).mean() * 100, "最大の負け%": h.ret.min() * 100,
                    "翌日中に届いた%": h.reach1.mean() * 100,
                    "利確%": share.get("target", 0), "損切り%": share.get("stop", 0) + share.get("both_stop", 0),
                    "窓で割った%": share.get("gap_stop", 0), "期限%": share.get("deadline", 0),
                    "日足なし件": int((h.why == "no_bars").sum()), "負けの平均%": h.ret[h.ret <= 0].mean() * 100,
                    "持った日数": h.held.mean(), "同時_平均": active.mean() if len(active) else 0,
                    "同時_最大": count.max(), "必要t": need})
R = pd.DataFrame(rep)


def verdict(name):
    a = R[R["形"] == name].set_index("期間")
    d, c = a.loc["発見用"], a.loc["確認用"]
    usable = d["平均%"] > 0 and d.t >= 2.8 and c["平均%"] > 0 and c.t >= 2
    text = "使える" if usable else "使えない" if c["平均%"] < 0 else "確認できない"
    if name == "W1":
        v = R[R["形"] == "V1"].set_index("期間")
        w = R[R["形"] == "W0"].set_index("期間")
        better = all(a.loc[p, "平均%"] > v.loc[p, "平均%"] and a.loc[p, "平均%"] > w.loc[p, "平均%"]
                     for p in ("発見用", "確認用"))
        text += "／V1より良い" if better else "／V1より良いとは言えない"
    return text


R["判定"] = R["形"].map(verdict)
pd.set_option("display.width", 320)
pd.set_option("display.max_columns", 40)
print(R.round(2).to_string(index=False))
R.round(4).to_csv(Path(__file__).with_name("result-v3.csv"), index=False)
print("その日の候補の過去の届いた割合の中央値：平均 %.1f%%" % (100 * np.mean(list(CUT.values()))))
