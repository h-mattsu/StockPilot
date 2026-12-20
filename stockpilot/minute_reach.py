"""Do sell prices named by how often they are reached keep that share (mini-swing-v10,
docs/analysis/mini-swing/protocol-v10.md)?

Each fill's best rise before the -3% stop or the close, in units of the stock's daily range, gives the multiples that
half, three and one in ten of the first period's fills passed; the second period checks them.
"""

import json
from pathlib import Path
from statistics import fmean

from . import minute_swing as mw, watch_page as page
from .swing_data import load

VERSION = "mini-swing-v10"
SHARES = {50: (8, 12), 30: (7, 11), 10: (5, 8)}  # allowed gap in points: every fill, each third by daily range
KINDS = ("上げる", "目安", "下げる")
STOP = -3.0


def limits(history, limit):
    """The page's raised, suggested and lowered limits."""
    close = history[-1][5]
    sma = sum(b[4] for b in history[-20:]) / 20 * close / history[-1][4]
    up = page.raised_limit(close, dict(price=limit), history, sma)
    down = page.lowered_limit(close, dict(price=limit), history)
    return {"上げる": up and up["price"], "目安": limit, "下げる": down and down["price"]}


def best_rise(bars, filled):
    at, buy, _ = filled
    stop, best = page.plan_prices(buy, dict(stop_pct=STOP))[1], buy
    for n in range(at, len(bars)):
        if bars[n][3] <= stop:
            break
        if n > at:
            best = max(best, bars[n][2])
    return best / buy - 1


def multiples(rows, scaled=True):
    values = sorted((best_rise(r["bars"], r["filled"]) / (r["moves"] if scaled else 1.0) for r in rows), reverse=True)
    return {s: values[int(len(values) * s / 100)] for s in SHARES}


def reached(rows, found, scaled=True):
    """Actual share per named share when each fill is sold at its own price."""
    out = {}
    for s, k in found.items():
        hits = []
        for r in rows:
            price = page.reach_price(r["buy"], r["moves"] if scaled else 1.0, k)
            hits.append(best_rise(r["bars"], r["filled"]) > price / r["buy"] - 1 + 1e-12)
        out[s] = round(100 * fmean(hits), 1)
    return out


def check(rows):
    first, second = [r for r in rows if r["day"] < mw.SECOND_HALF], [r for r in rows if r["day"] >= mw.SECOND_HALF]
    ordered = sorted(second, key=lambda r: (r["moves"], r["day"], r["code"]))
    thirds = [ordered[i * len(ordered) // 3:(i + 1) * len(ordered) // 3] for i in range(3)]
    found, fixed = multiples(first), multiples(first, False)
    whole, parts = reached(second, found), [reached(t, found) for t in thirds]
    good = all(abs(whole[s] - s) <= a and all(abs(p[s] - s) <= b for p in parts) for s, (a, b) in SHARES.items())
    return dict(verdict="合格" if good else "不合格", fills=[len(first), len(second)], first_multiples=found,
                second_reached=whole, second_by_range=parts,
                range_pct=[round(100 * fmean(r["moves"] for r in t), 2) for t in thirds],
                fixed_pct={s: round(100 * v, 2) for s, v in fixed.items()}, fixed_reached=reached(second, fixed, False),
                fixed_by_range=[reached(t, fixed, False) for t in thirds], multiples=multiples(rows))


def mean_result(rows, multiple):
    """Reference: the mean of selling at the named price against +1%."""
    mine, base = [], []
    for r in rows:
        price = page.reach_price(r["buy"], r["moves"], multiple)
        hit = best_rise(r["bars"], r["filled"]) > price / r["buy"] - 1 + 1e-12
        mine.append(price / r["buy"] - 1 if hit else mw.trade(r["bars"], r["filled"], None, STOP)[0])
        base.append(mw.trade(r["bars"], r["filled"], *mw.PLAN)[0])
    return dict(named_pct=round(100 * fmean(mine), 3), plus_1_pct=round(100 * fmean(base), 3))


def run(root, out, supply_root="data/supply", store="data/plan-test", minute_root="data/minute"):
    notes, verdicts, tables = {}, {}, {}
    book, _ = mw.orders(root, supply_root, store, notes=notes)
    moves = {key: page.daily_range(history) for key, (history, _) in notes.items()}
    priced = {key: limits(*note) for key, note in notes.items()}
    for kind in KINDS:
        rows, _ = mw.replay({day: [(c, priced[day, c][kind], daily) for c, _, daily in made if priced[day, c][kind]]
                             for day, made in book.items()}, minute_root)
        rows = [dict(r, moves=moves[r["day"], r["code"]]) for r in rows]
        tables[kind] = check(rows)
        verdicts[kind] = tables[kind]["verdict"]
        tables[kind]["reference_mean"] = mean_result(rows, tables[kind]["multiples"][30])
    sha = Path("docs/analysis/mini-swing/protocol-v10-sha256.txt").read_text().split()[0]
    result = dict(version=VERSION, protocol_sha256=sha, verdicts=verdicts, results=tables)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v10.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result


HOLDS = (1, 2, 3, 5)  # sessions held, the day of the purchase being the first


def held(row, later, sessions, target=None, stop_pct=STOP):
    """``(best rise before the stop, stop touched, return)`` of one fill held up to ``sessions`` with a sell limit at
    ``target``. The first day is read on minute bars, ``later`` (open, high, low, close as traded) on daily bars: a day
    reaching both counts as the stop, and an open beyond either order trades at that open."""
    bars, (at, buy, _) = row["bars"], row["filled"]
    stop, best, sold = page.plan_prices(buy, dict(stop_pct=stop_pct))[1], buy, None
    for n in range(at, len(bars)):
        if bars[n][3] <= stop:
            return best / buy - 1, True, sold if sold is not None else (stop if n == at else min(bars[n][1], stop)) / buy - 1
        if n > at:
            best = max(best, bars[n][2])
            if sold is None and target is not None and bars[n][2] > target:
                sold = target / buy - 1
    last = bars[-1][4]
    for opened, high, low, close in later[:sessions - 1]:
        if opened > stop:
            best = max(best, opened)
            if sold is None and target is not None and opened > target:
                sold = opened / buy - 1
        if low <= stop:
            return best / buy - 1, True, sold if sold is not None else min(opened, stop) / buy - 1
        best, last = max(best, high), close
        if sold is None and target is not None and high > target:
            sold = target / buy - 1
    return best / buy - 1, False, sold if sold is not None else last / buy - 1


def by_day(rows, multiples_of):
    """Per sessions held: the share reaching each of the page's sell prices before the stop, the share that touched
    -2% and -3% (also after the sell price), and the result of the page's recommended sale."""
    out = {}
    for n in HOLDS:
        price = lambda r, share: page.reach_price(r["buy"], r["moves"], multiples_of[share])
        pct = lambda hits: round(100 * fmean(hits), 1)
        rises = [held(r, r["later"], n) for r in rows]
        sales = [(r, held(r, r["later"], n, price(r, page.BEST_SHARE))[2]) for r in rows]
        mean = lambda keep: round(100 * fmean(v for r, v in sales if keep(r)), 3)
        out[n] = dict(
            reached={s: pct(up > price(r, s) / r["buy"] - 1 + 1e-12 for r, (up, _, _) in zip(rows, rises)) for s in SHARES},
            touched={"-2": pct(held(r, r["later"], n, stop_pct=-2.0)[1] for r in rows), "-3": pct(hit for _, hit, _ in rises)},
            sale=dict(mean_pct=mean(lambda r: True), first_half_pct=mean(lambda r: r["day"] < mw.SECOND_HALF),
                      second_half_pct=mean(lambda r: r["day"] >= mw.SECOND_HALF), win_pct=pct(v > 0 for _, v in sales),
                      loss_3_pct=pct(v < -0.029 for _, v in sales), worst_pct=round(100 * min(v for _, v in sales), 1)))
    return out


def run_days(root, out, supply_root="data/supply", store="data/plan-test", minute_root="data/minute"):
    """The page's sell prices when a fill is held for more sessions (reach-days.json): a description of seen data."""
    notes, tables = {}, {}
    book, _ = mw.orders(root, supply_root, store, notes=notes)
    priced = {key: limits(*note) for key, note in notes.items()}
    sessions, bars, _, _ = load(root, min(book))
    daily = dict(bars())
    place = {d: i for i, d in enumerate(sessions)}
    for kind in KINDS:
        rows, _ = mw.replay({day: [(c, priced[day, c][kind], bar) for c, _, bar in made if priced[day, c][kind]]
                             for day, made in book.items()}, minute_root)
        kept = []
        for r in rows:
            scale = r["bars"][-1][4] / daily[r["day"]][r["code"]][3]
            later = [daily[d].get(r["code"]) for d in sessions[place[r["day"]] + 1:place[r["day"]] + max(HOLDS)]]
            if len(later) == max(HOLDS) - 1 and all(b and None not in b[:4] for b in later):
                kept.append(dict(r, moves=page.daily_range(notes[r["day"], r["code"]][0]),
                                 later=[tuple(v * scale for v in b[:4]) for b in later]))
        tables[kind] = dict(fills=len(kept), left_out=len(rows) - len(kept), by_day=by_day(kept, page.REACH_MULTIPLES[kind]))
    result = dict(kind="既に見たデータの集計（検証ではない）", first_buy_day=str(min(book)), last_buy_day=str(max(book)),
                  stop_pct=STOP, results=tables)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "reach-days.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result
