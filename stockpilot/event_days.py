"""Limit buys and the day's moves after a US night and after results (mini-swing-v11,
docs/analysis/mini-swing/protocol-v11.md).

The orders, fills and sells are those of ``minute_swing``; this module only groups them by what happened before the open.
"""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
import json
from pathlib import Path
import random
from statistics import fmean

from . import minute_reach as mr, minute_swing as mw, us_overnight, watch_page as page
from .score_swing import MAX_LOT

VERSION = "mini-swing-v11"
DAILY_FIRST, DAILY_HALF = date(2017, 1, 1), date(2022, 1, 1)
CLOSE_MOVED = date(2024, 11, 5)  # the close moved from 15:00 to 15:30
MIN_TURNOVER, NIGHT, GAP, AWAY, APART = 5e8, 1.0, 3.0, 10, 3
POINT, MIN_ROWS = 0.0015, 30
HISTORY = page.LOOKBACK + 25
METRICS = ("filled", "reach30", "stop", "result")


def reaction_day(day, time, sessions):
    """The first session that opens after the disclosure, None when it came during trading."""
    i = bisect_left(sessions, day)
    if i == len(sessions) or sessions[i] != day:
        return sessions[i] if i < len(sessions) else None
    if time < "09:00":
        return day
    if time >= ("15:30" if day >= CLOSE_MOVED else "15:00"):
        return sessions[i + 1] if i + 1 < len(sessions) else None
    return None


def results_days(supply_root, sessions):
    """``{code: {reaction session: operating profit up / down / None}}`` and counts; first disclosure of a period only."""
    from . import supply_data

    out, count, seen, profit = defaultdict(dict), Counter(), set(), {}
    for p in sorted((Path(supply_root) / "fins_summary").glob("*.json.gz")):
        day = date.fromisoformat(p.name[:10])
        for r in sorted(supply_data.read(supply_root, "fins_summary", day) or [], key=lambda r: r.get("DiscTime") or ""):
            if "FinancialStatements" not in (r.get("DocType") or ""):
                continue
            code, kind, end = r["Code"], r.get("CurPerType"), r.get("CurPerEn") or ""
            if (code, kind, end) in seen:
                continue
            seen.add((code, kind, end))
            now = float(r["OP"]) if r.get("OP") not in (None, "") else None
            before = profit.get((code, kind, f"{int(end[:4]) - 1}{end[4:7]}")) if end else None
            if now is not None and end:
                profit[code, kind, end[:7]] = now
            if not sessions[0] <= day <= sessions[-1] or not r.get("DiscTime"):
                continue
            on = reaction_day(day, r["DiscTime"], sessions)
            count["used" if on else "during trading"] += 1
            if on:
                out[code][on] = None if None in (now, before) or now == before else "増益" if now > before else "減益"
    return out, dict(count)


def control_days(days, sessions):
    """The sessions ten before and ten after each results day that are not near another one."""
    index = {d: i for i, d in enumerate(sessions)}
    mine = sorted(index[d] for d in days)
    near = lambda i: bisect_right(mine, i + APART) > bisect_left(mine, i - APART)
    return {sessions[i] for at in mine for i in (at - AWAY, at + AWAY) if 0 <= i < len(sessions) and not near(i)}


def daily_pass(root, supply_root, events, log=print):
    """The results-day moves on daily bars, and the orders of results days and control days in the minute period."""
    from .swing_data import load

    sessions, bars, _, _ = load(root, DAILY_FIRST - timedelta(days=10), mw.LAST_BUY)
    controls = {code: control_days(days, sessions) for code, days in events.items()}
    moves, books, notes, count = [], {"決算": {}, "ふだん": {}}, {}, Counter()
    history, prev = defaultdict(lambda: deque(maxlen=HISTORY)), {}
    for n, (day, rows) in enumerate(bars()):
        sectors = us_overnight.read_sectors(supply_root, day) or {}
        liquid = [c for c, p in prev.items() if (p[5] or 0) >= MIN_TURNOVER and p[3] and p[6]
                  and sectors.get(c) not in (None, "9999")]
        if day >= DAILY_FIRST:
            seen = {c: (100 * (b[0] / prev[c][3] - 1), 100 * (b[3] / b[0] - 1), 100 * (b[1] - b[2]) / prev[c][3])
                    for c in liquid if (b := rows.get(c)) and None not in b[:4]}
            if seen:
                mean = [fmean(v[k] for v in seen.values()) for k in range(3)]
                for c, v in seen.items():
                    if day in events.get(c, ()):
                        moves.append(dict(day=day, code=c, profit=events[c][day], gap=v[0] - mean[0],
                                          intraday=v[1] - mean[1], range=v[2], usual_range=mean[2]))
        if mw.FIRST_BUY <= day <= mw.LAST_BUY:
            for c in liquid:
                kind = "決算" if day in events.get(c, ()) else "ふだん" if day in controls.get(c, ()) else None
                if kind is None or prev[c][6] * 100 > MAX_LOT or len(history[c]) < HISTORY:
                    continue
                past = list(history[c])
                price, rate = mw.limit_of(past)
                if rate is None or round(100 * rate) < 100 * page.CANDIDATE_MIN:
                    continue
                b, scale, traded = rows.get(c), past[-1][5] / past[-1][4], None
                if b and None not in b[:4] and b[6]:
                    if abs(b[6] / b[3] / scale - 1) > 0.01:
                        count["split"] += 1
                        continue
                    traded = tuple(v * b[6] / b[3] for v in b[:4])
                books[kind].setdefault(day, []).append((c, price, traded))
                notes[day, c] = (past, price)
        if day >= mw.FIRST_BUY - timedelta(days=200):
            for c, b in rows.items():
                if None not in b[:4] and b[6]:
                    history[c].append((day, b[0], b[1], b[2], b[3], b[6]))
        prev = rows
        if n % 500 == 0:
            log(f"{day} まで")
    return moves, books, notes, dict(count)


def low_time(bars):
    time = min(bars, key=lambda b: b[3])[0]
    return "9:30まで" if time < "09:30" else "前場の残り" if time < mw.AFTERNOON else "後場"


def measure(book, notes, minute_root):
    """One row per order: the fill, what followed it, and the day's shape."""
    out, count, months = [], Counter(), defaultdict(dict)
    for day, made in book.items():
        months[day.year, (day.month - 1) // 4][day] = made
    for part in months.values():
        # An unlimited price fills every order at the open, so each comes back with its minutes.
        every, seen = mw.replay({d: [(c, float("inf"), b) for c, _, b in made] for d, made in part.items()}, minute_root)
        count.update(seen)
        out += [dict(day=d, filled=0.0) for d, made in part.items() for _, _, b in made if b is None]
        for r in every:
            history, limit = notes[r["day"], r["code"]]
            bars, filled, before = r["bars"], mw.fill(r["bars"], limit), history[-1][5]
            row = dict(day=r["day"], filled=float(filled is not None), low=low_time(bars),
                       gap=100 * (bars[0][1] / before - 1), intraday=100 * (bars[-1][4] / bars[0][1] - 1))
            if filled:
                buy = filled[1]
                price = page.reach_price(buy, page.daily_range(history), page.REACH_MULTIPLES["目安"][30])
                hit = mr.best_rise(bars, filled) > price / buy - 1 + 1e-12
                value, why = mw.trade(bars, filled, None, mw.PLAN[1])
                row.update(reach30=float(hit), stop=float(why == "stop"), result=mw.trade(bars, filled, *mw.PLAN)[0],
                           result30=price / buy - 1 if hit else value, opening=float(filled[2] and filled[0] == 0))
            out.append(row)
    if count["checked"] < 0.99 * (count["checked"] + count["mismatch"]):
        raise ValueError(f"照合：分足と日足の四本値が合いません（{dict(count)}）")
    return out, dict(count)


def difference(mine, base, half, rounds=mw.ROUNDS, seed=1):
    """The protocol's rule for mean(mine) - mean(base); both are ``[(day, value)]`` and an empty base means zero."""
    mean = lambda rows: fmean(v for _, v in rows) if rows else 0.0
    parts = [([r for r in rows if r[0] < half], [r for r in rows if r[0] >= half]) for rows in (mine, base)]
    out = dict(n=len(mine), base_n=len(base), value=round(100 * mean(mine), 3), base=round(100 * mean(base), 3))
    if any(len(p) < MIN_ROWS for rows, pair in zip((mine, base), parts) if rows is mine or base for p in pair):
        return dict(out, verdict="件数不足")
    months = defaultdict(lambda: [0.0, 0, 0.0, 0])
    for k, rows in ((0, mine), (2, base)):
        for day, v in rows:
            months[day.strftime("%Y-%m")][k] += v
            months[day.strftime("%Y-%m")][k + 1] += 1
    sums, rng, drawn = list(months.values()), random.Random(seed), []
    while len(drawn) < rounds:
        a, n, b, m = map(sum, zip(*rng.choices(sums, k=len(sums))))
        if n and (m or not base):
            drawn.append(a / n - (b / m if base else 0.0))
    drawn.sort()
    low, high = drawn[int(POINT * rounds)], drawn[int((1 - POINT) * rounds)]
    first, second = (mean(parts[0][i]) - mean(parts[1][i]) for i in (0, 1))
    real = min(first, second, low) > 0 or max(first, second, high) < 0
    pct = lambda v: round(100 * v, 3)
    return dict(out, verdict="差がある" if real else "差を確認できない", diff=pct(mean(mine) - mean(base)), first=pct(first),
                second=pct(second), low=pct(low), high=pct(high))


def compare(rows, base):
    pick = lambda group, k: [(r["day"], r[k]) for r in group if k in r]
    return {k: difference(pick(rows, k), pick(base, k), mw.SECOND_HALF) for k in METRICS}


def describe(rows):
    mean = lambda k, scale=1: round(scale * fmean(v), 2 if scale == 1 else 1) if (v := [r[k] for r in rows if k in r]) else None
    lows = Counter(r["low"] for r in rows if "low" in r)
    return dict(days=len({r["day"] for r in rows}), orders=len(rows), fills=int(sum(r["filled"] for r in rows)),
                filled_pct=mean("filled", 100), reach30_pct=mean("reach30", 100), stop_pct=mean("stop", 100),
                opening_fill_pct=mean("opening", 100), gap_pct=mean("gap"), intraday_pct=mean("intraday"),
                result_pct=round(100 * fmean(v), 3) if (v := [r["result"] for r in rows if "result" in r]) else None,
                result30_pct=round(100 * fmean(v), 3) if (v := [r["result30"] for r in rows if "result30" in r]) else None,
                low_time_pct={k: round(100 * v / sum(lows.values()), 1) for k, v in lows.most_common()})


def describe_moves(rows):
    if not rows:
        return dict(n=0)
    mean = lambda k: round(fmean(r[k] for r in rows), 2)
    return dict(n=len(rows), gap_pct=mean("gap"), intraday_pct=mean("intraday"), range_pct=mean("range"),
                usual_range_pct=mean("usual_range"), intraday_up_pct=round(100 * fmean(r["intraday"] > 0 for r in rows), 1))


def score_moves(moves):
    groups = {"窓 +3%以上": [r for r in moves if r["gap"] >= GAP], "窓 −3〜+3%": [r for r in moves if abs(r["gap"]) < GAP],
              "窓 −3%以下": [r for r in moves if r["gap"] <= -GAP]}
    judged = {k: difference([(r["day"], r["intraday"] / 100) for r in groups[k]], [], DAILY_HALF)
              for k in ("窓 +3%以上", "窓 −3%以下")}
    return judged, dict({k: describe_moves(g) for k, g in groups.items()}, すべて=describe_moves(moves),
                        **{k: describe_moves([r for r in moves if r["profit"] == k]) for k in ("増益", "減益")})


def run(root, out, supply_root="data/supply", store="data/plan-test", minute_root="data/minute"):
    closes, spx_sha = us_overnight.spx()
    nights = us_overnight.Nights(us_overnight.changes(closes))
    sessions = [date.fromisoformat(d) for d in json.loads((Path(root) / "sessions.json").read_text())]
    events, found = results_days(supply_root, [d for d in sessions if DAILY_FIRST - timedelta(days=10) <= d <= mw.LAST_BUY])
    moves, books, notes, left_out = daily_pass(root, supply_root, events)
    after = {k: measure(b, notes, minute_root) for k, b in books.items()}
    noted = {}
    book, _ = mw.orders(root, supply_root, store, notes=noted)
    rows, count = measure(book, noted, minute_root)
    for r in rows:
        r["us"] = nights.before(r["day"])
    known = [r for r in rows if r["us"] is not None]
    by = {"下げ": [r for r in known if r["us"] <= -NIGHT], "普通": [r for r in known if abs(r["us"]) < NIGHT],
          "上げ": [r for r in known if r["us"] >= NIGHT]}
    judged, shape = score_moves(moves)
    sha = Path("docs/analysis/mini-swing/protocol-v11-sha256.txt").read_text().split()[0]
    result = dict(
        version=VERSION, protocol_sha256=sha, spx_sha256=spx_sha,
        counts=dict(us=count, us_unknown=len(rows) - len(known), results=found, left_out=left_out,
                    **{k: c for k, (_, c) in after.items()}),
        verdicts=dict({f"米国 {k}": compare(by[k], by["普通"]) for k in ("下げ", "上げ")},
                      決算の直後=compare(after["決算"][0], after["ふだん"][0]), 決算の日中=judged),
        us=dict({k: describe(g) for k, g in by.items()}, **{"参考 −2%以下": describe([r for r in known if r["us"] <= -2]),
                                                          "参考 +2%以上": describe([r for r in known if r["us"] >= 2])}),
        results={k: describe(g) for k, (g, _) in after.items()}, results_daily=shape)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v11.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result
