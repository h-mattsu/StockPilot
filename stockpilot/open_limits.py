"""Limits placed from the open, and how far prices moved from the open (mini-swing-v13,
docs/analysis/mini-swing/protocol-v13.md).

The orders, fills and sells are those of ``minute_swing`` and ``event_days``. ``A`` is the page's limit set before
the open, ``B`` moves it at 9:05 to the same depth under the open on days that opened above the previous close, ``C``
raises it before the open by the gap last night's S&P 500 points to (sector slopes fitted before the period).
"""

from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from math import sqrt
from pathlib import Path
from statistics import fmean

from . import event_days as ev, minute_reach as mr, minute_swing as mw, us_overnight, watch_page as page

VERSION = "mini-swing-v13"
FIT_FIRST, FIT_LAST = date(2017, 1, 1), date(2024, 11, 30)
MOVE_AT = "09:05"
STOP = -3.0
STEPS = (0.5, 1.0, 1.5, 2.0, 3.0)
GAPS = ((None, -1.0, "≦−1%"), (-1.0, -0.3, "−1〜−0.3%"), (-0.3, 0.3, "−0.3〜+0.3%"), (0.3, 1.0, "+0.3〜+1%"),
        (1.0, None, "≧+1%"))


def slopes(root, supply_root, nights):
    """Per sector, % of gap per 1% of S&P 500 over the fitting years only."""
    days = us_overnight.sector_days(root, supply_root, nights, FIT_FIRST, FIT_LAST)
    out = {}
    for code in us_overnight.NAMES:
        rows = [(us, x[code][0]) for _, us, x in days if code in x]
        if len(rows) >= 500:
            out[code] = us_overnight.slope([r[0] for r in rows], [r[1] for r in rows])
    return out


def moved_fill(bars, filled_a, close, limit):
    """B: keep A's fill before 9:05; on a day that opened above ``close``, the limit at the open's depth from 9:05."""
    opened = bars[0][1]
    if opened <= close:
        return filled_a, limit
    start = next((n for n, b in enumerate(bars) if b[0] >= MOVE_AT), None)
    if filled_a and (start is None or filled_a[0] < start):
        return filled_a, limit
    if start is None:
        return None, limit
    moved = page.tick_floor(opened * limit / close)
    found = mw.fill(bars[start:], moved)
    return (found and (found[0] + start, found[1], found[2])), moved


def raised_limit(limit, close, gap):
    """C: the limit raised by the predicted gap when it is up, never above the previous close."""
    if gap is None or gap <= 0:
        return limit
    return max(limit, min(page.tick_floor(limit * (1 + gap / 100)), page.tick_floor(close)))


def outcome(bars, filled, history):
    """Return of one fill sold at the 3-in-10 price, -3% or the close (``event_days``'s ``result30``), and flags."""
    if not filled:
        return None
    buy = filled[1]
    price = page.reach_price(buy, page.daily_range(history), page.REACH_MULTIPLES["目安"][30])
    hit = mr.best_rise(bars, filled) > price / buy - 1 + 1e-12
    value, why = mw.trade(bars, filled, None, STOP)
    return dict(value=price / buy - 1 if hit else value, reach30=float(hit), stop=float(not hit and why == "stop"))


def from_open(bars):
    """How far the price went from the open after the first minute, and the close against the open."""
    opened, rest = bars[0][1], bars[1:]
    high = max((b[2] for b in rest), default=opened)
    low = min((b[3] for b in rest), default=opened)
    return dict(up={s: float(high > opened * (1 + s / 100)) for s in STEPS},
                down={s: float(low <= opened * (1 - s / 100)) for s in STEPS},
                close=100 * (bars[-1][4] / opened - 1))


def measure(book, notes, minute_root, nights, sectors_of, beta):
    """One row per order with the three ways of buying."""
    out, count, parts = [], Counter(), defaultdict(dict)
    for day, made in book.items():
        parts[day.year, (day.month - 1) // 4][day] = made
    for part in parts.values():
        every, seen = mw.replay({d: [(c, float("inf"), b) for c, _, b in made] for d, made in part.items()}, minute_root)
        count.update(seen)
        for r in every:
            history, limit = notes[r["day"], r["code"]]
            bars, close, us = r["bars"], history[-1][5], nights.before(r["day"])
            slope = beta.get(sectors_of(r["day"], r["code"]))
            gap = None if us is None or slope is None else slope * us
            a = mw.fill(bars, limit)
            b, moved = moved_fill(bars, a, close, limit)
            c_limit = raised_limit(limit, close, gap)
            c = mw.fill(bars, c_limit)
            row = dict(day=r["day"], code=r["code"], us=us, predicted=gap, gap=100 * (bars[0][1] / close - 1),
                       up_open=bars[0][1] > close, up_predicted=gap is not None and gap > 0,
                       open_buy=outcome(bars, (0, bars[0][1], True), history), moves=from_open(bars))
            for name, filled in (("A", a), ("B", b), ("C", c)):
                row[name] = outcome(bars, filled, history)
            out.append(row)
    if count["checked"] < 0.99 * (count["checked"] + count["mismatch"]):
        raise ValueError(f"照合：分足と日足の四本値が合いません（{dict(count)}）")
    return out, dict(count)


def per_order(row, name):
    return row[name]["value"] if row[name] else 0.0


def sign_of(values):
    """The protocol's rule for a mean against zero; ``values`` are ``(day, value)``."""
    found = ev.difference(values, [], mw.SECOND_HALF)
    if found["verdict"] == "差がある":
        found["verdict"] = "プラス" if found["value"] > 0 else "マイナス"
    elif found["verdict"] == "差を確認できない":
        found["verdict"] = "確認できない"
    return found


def judge(rows):
    up_open = [r for r in rows if r["up_open"]]
    up_pred = [r for r in rows if r["up_predicted"]]
    return {
        "1 B−A 注文1回あたり（上げて始まった日）":
            ev.difference([(r["day"], per_order(r, "B") - per_order(r, "A")) for r in up_open], [], mw.SECOND_HALF),
        "2 C−A 注文1回あたり（予想の窓がプラスの日）":
            ev.difference([(r["day"], per_order(r, "C") - per_order(r, "A")) for r in up_pred], [], mw.SECOND_HALF),
        "3 B 約定1回あたり（上げて始まった日）": sign_of([(r["day"], r["B"]["value"]) for r in up_open if r["B"]]),
        "4 C 約定1回あたり（予想の窓がプラスの日）": sign_of([(r["day"], r["C"]["value"]) for r in up_pred if r["C"]]),
    }


def describe(rows):
    out = dict(days=len({r["day"] for r in rows}), orders=len(rows))
    if not rows:
        return out
    for name in ("A", "B", "C"):
        fills = [r[name] for r in rows if r[name]]
        mean = lambda k: round(100 * fmean(f[k] for f in fills), 1) if fills else None
        out[name] = dict(filled_pct=round(100 * len(fills) / len(rows), 1), reach30_pct=mean("reach30"),
                         stop_pct=mean("stop"),
                         per_fill_pct=round(100 * fmean(f["value"] for f in fills), 3) if fills else None,
                         per_order_pct=round(100 * fmean(per_order(r, name) for r in rows), 3))
    return out


def correlation(xs, ys):
    mx, my = fmean(xs), fmean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx, syy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
    return round(sxy / sqrt(sxx * syy), 3) if sxx and syy else None


def night_of(us):
    return None if us is None else "−1%以下" if us <= -1 else "+1%以上" if us >= 1 else "±1%未満"


def gap_of(gap):
    return next(label for low, high, label in GAPS if (low is None or gap > low) and (high is None or gap <= high))


def moves(rows):
    if not rows:
        return dict(orders=0)
    pct = lambda vs: round(100 * fmean(vs), 1)
    buys = [r["open_buy"]["value"] for r in rows]
    return dict(orders=len(rows), gap_pct=round(fmean(r["gap"] for r in rows), 2),
                up_pct={f"+{s}%": pct([r["moves"]["up"][s] for r in rows]) for s in STEPS},
                down_pct={f"−{s}%": pct([r["moves"]["down"][s] for r in rows]) for s in STEPS},
                open_to_close_pct=round(fmean(r["moves"]["close"] for r in rows), 2),
                buy_at_open_pct=round(100 * fmean(buys), 3))


def reference(rows):
    known = [r for r in rows if r["us"] is not None]
    nights = {k: [r for r in known if night_of(r["us"]) == k] for k in ("−1%以下", "±1%未満", "+1%以上")}
    predicted = [r for r in known if r["predicted"] is not None]
    return dict(
        buying={"上げて始まった日": describe([r for r in rows if r["up_open"]]),
                "予想の窓がプラスの日": describe([r for r in rows if r["up_predicted"]]),
                "全部の日": describe(rows), **{f"前夜 {k}": describe(g) for k, g in nights.items()}},
        prediction=dict(orders=len(predicted),
                        r_us=correlation([r["us"] for r in predicted], [r["gap"] for r in predicted]),
                        r_predicted=correlation([r["predicted"] for r in predicted], [r["gap"] for r in predicted]),
                        gap_by_night={k: dict(orders=len(g), gap_pct=round(fmean(r["gap"] for r in g), 2) if g else None,
                                              predicted_pct=round(fmean(r["predicted"] for r in g if r["predicted"] is not None), 2)
                                              if any(r["predicted"] is not None for r in g) else None)
                                      for k, g in nights.items()}),
        from_open=dict({"全部": moves(rows)}, **{f"窓 {label}": moves([r for r in rows if gap_of(r["gap"]) == label])
                                                 for _, _, label in GAPS},
                       **{f"前夜 {k}": moves(g) for k, g in nights.items()}))


def run(root, out, supply_root="data/supply", store="data/plan-test", minute_root="data/minute", log=print):
    closes, spx_sha = us_overnight.spx()
    nights = us_overnight.Nights(us_overnight.changes(closes))
    beta = slopes(root, supply_root, nights)
    log(f"業種の係数：{len(beta)}業種")
    noted = {}
    book, split = mw.orders(root, supply_root, store, notes=noted, log=log)
    sectors_of = lambda day, code: (us_overnight.read_sectors(supply_root, day) or {}).get(code)
    rows, count = measure(book, noted, minute_root, nights, sectors_of, beta)
    sha = Path("docs/analysis/mini-swing/protocol-v13-sha256.txt").read_text().split()[0]
    result = dict(version=VERSION, protocol_sha256=sha, spx_sha256=spx_sha,
                  first_buy_day=str(min(book)), last_buy_day=str(max(book)),
                  counts=dict(count, split=split, us_unknown=sum(r["us"] is None for r in rows)),
                  slopes={us_overnight.NAMES[k]: round(v, 3) for k, v in sorted(beta.items())},
                  verdicts=judge(rows), **reference(rows))
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v13.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result
