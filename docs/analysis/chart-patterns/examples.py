"""Pick, for each chart pattern, the newest example that went as the pattern says and the newest that did not.

Examples only (chosen by their outcome, never averaged): 2025-01 to 2026-12, Prime stocks among the 300 most traded
(20-day turnover) with 100 shares at most 500,000 yen. Outcome: buy at the next open, the close 3 sessions later
(the buy day is day 1). Writes examples.json beside this file.
"""
import json
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np

REPO = Path("/workspaces/StockPilot")
sys.path.insert(0, str(REPO))
from stockpilot import swing_data  # noqa: E402

FIRST, START, LAST = date(2024, 8, 1), date(2025, 1, 1), date(2026, 12, 23)
sessions, bars, masters, topix = swing_data.load(REPO / "data/swing", FIRST, LAST)
days = list(sessions)
n = len(days)
codes = set()
table = {}
for i, (day, rows) in enumerate(bars()):
    for code, b in rows.items():
        if b[0] is None or b[3] is None:
            continue
        table.setdefault(code, {})[i] = b[:6]
print("loaded", len(table), "codes", n, "sessions", file=sys.stderr)

F = {}
for code, by in table.items():
    a = np.full((n, 6), np.nan)
    for i, b in by.items():
        a[i] = [np.nan if v is None else v for v in b]
    F[code] = a


def sma(x, k):
    out = np.full_like(x, np.nan)
    c = np.nancumsum(np.nan_to_num(x))
    out[k - 1:] = (c[k - 1:] - np.r_[0, c[:-k]]) / k
    return out


# turnover rank per day (20-day average), Prime, 100 shares <= 500k
tv = {c: sma(np.nan_to_num(a[:, 5]), 20) for c, a in F.items()}
month_market = lambda i, c: masters.get(f"{days[i]:%Y-%m}", {}).get(c)
top = {}
for i in range(n):
    if days[i] < START or i + 4 >= n:
        continue
    cand = [(tv[c][i], c) for c, a in F.items() if not np.isnan(a[i, 3]) and month_market(i, c) == "0111"
            and a[i, 3] * 100 <= 500_000]
    top[i] = {c for _, c in sorted(cand, reverse=True)[:300]}


def patterns(a):
    o, h, l, c, v = a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4]
    s25, s75, va = sma(c, 25), sma(c, 75), sma(v, 20)
    prev = np.r_[np.nan, c[:-1]]
    body = np.abs(c - o)
    rng = h - l
    lower = np.minimum(o, c) - l
    r5 = c / np.r_[[np.nan] * 5, c[:-5]] - 1
    r10 = c / np.r_[[np.nan] * 10, c[:-10]] - 1
    low20 = np.array([np.nanmin(l[max(0, i - 20):i]) if i >= 20 else np.nan for i in range(len(c))])
    out = {
        "hammer": (r5 <= -0.05) & (lower >= 2 * body) & (lower >= 0.5 * rng) & (c >= l + rng * 2 / 3) & (rng > 0),
        "engulf": (r5 <= -0.04) & (np.r_[np.nan, c[:-1]] < np.r_[np.nan, o[:-1]]) & (c > o)
                  & (o <= np.r_[np.nan, c[:-1]]) & (c >= np.r_[np.nan, o[:-1]]),
        "pullback": (s75 > np.r_[[np.nan] * 10, s75[:-10]]) & (c > s75) & (l <= s25) & (c > s25) & (c > o)
                    & (np.array([np.nanmax(h[max(0, i - 10):i]) if i >= 10 else np.nan for i in range(len(c))]) >= s25 * 1.05),
        "climax": (r10 <= -0.10) & (v >= 3 * va) & (c >= l + rng / 2) & (rng > 0),
        "rejected": (s25 < np.r_[[np.nan] * 5, s25[:-5]]) & (h >= s25) & (c < s25) & (c < o),
        "breakdown": c < low20,
        "heavy_red": (c / o - 1 <= -0.04) & (v >= 2 * va) & (c <= l + rng / 4),
        "gap_down": (o / prev - 1 <= -0.03) & (c < prev),
    }
    # double bottom: a low 10-40 sessions back, a second low within 2% in the last 9, a peak 5% over it between,
    # and today the first close over that peak
    db = np.zeros(len(c), bool)
    for t in range(45, len(c)):
        w1 = l[t - 40:t - 9]
        if np.all(np.isnan(w1)):
            continue
        i1 = t - 40 + int(np.nanargmin(w1))
        w2 = l[t - 9:t]
        if np.all(np.isnan(w2)):
            continue
        i2 = t - 9 + int(np.nanargmin(w2))
        if not abs(l[i2] / l[i1] - 1) <= 0.02 or i2 - i1 < 5:
            continue
        peak = np.nanmax(h[i1:i2 + 1])
        if peak >= l[i1] * 1.05 and c[t] > peak and c[t - 1] <= peak and np.nanmin(l[i2:t]) >= l[i1] * 0.98:
            db[t] = True
    out["double_bottom"] = db
    return out


BEAR = {"rejected", "breakdown", "heavy_red", "gap_down"}
found = {}
for code, a in F.items():
    pats = patterns(a)
    for name, hit in pats.items():
        for t in np.nonzero(np.nan_to_num(hit).astype(bool))[0]:
            if t not in top or code not in top[t] or t + 4 >= n:
                continue
            buy, out3 = a[t + 1, 0], a[t + 3, 3]
            if np.isnan(buy) or np.isnan(out3):
                continue
            r = out3 / buy - 1
            went = r <= -0.03 if name in BEAR else r >= 0.03
            failed = r >= 0.03 if name in BEAR else r <= -0.03
            if not (went or failed):
                continue
            key = (name, "went" if went else "failed")
            if key not in found or t > found[key][1]:
                found[key] = (code, t, r)

names = {}
try:
    for line in (REPO / ".env").read_text().splitlines():
        k, _, v = line.partition("=")
        if k.strip() == "JQUANTS_API_KEY":
            os.environ["JQUANTS_API_KEY"] = v.strip().strip('"')
    from stockpilot.jquants import JQuantsMarketData
    issues = JQuantsMarketData(os.environ["JQUANTS_API_KEY"]).issues(days[-1])
    names = {c: i.name for c, i in issues.items()}
except Exception as err:  # names are a nicety
    print("names:", err, file=sys.stderr)

out = {}
for (name, kind), (code, t, r) in sorted(found.items()):
    a = F[code]
    lo, hi = max(0, t - 34), min(n, t + 5)
    out.setdefault(name, {})[kind] = dict(
        code=code[:4], name=names.get(code, code[:4]), signal=str(days[t]), buy=str(days[t + 1]),
        result_pct=round(float(100 * r), 2), signal_index=int(t - lo),
        bars=[[str(days[i])] + [None if np.isnan(x) else round(float(x), 2) for x in a[i, :5]] for i in range(lo, hi)])
Path(__file__).with_name("examples.json").write_text(json.dumps(out, ensure_ascii=False))
for name, v in out.items():
    print(name, {k: (e["name"], e["signal"], e["result_pct"]) for k, e in v.items()})
