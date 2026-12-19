"""Replay of the mini swing and the limit-buy day trade (mini-swing-v1, docs/analysis/mini-swing/protocol.md).

Daily bars only: where the order inside a day is unknown, the losing side is counted (the stop before the target,
a target on a limit-fill day only when the close is above it). ``simulate`` is one trade; ``run`` replays the grid
over the cached bars of ``stockpilot.swing_data`` and scores it by the protocol's fixed rules.
"""

from datetime import date
from hashlib import sha256
import json
import random
from pathlib import Path
from statistics import fmean

VERSION = "mini-swing-v1"
DIPS = (0.0, 0.01, 0.02)
TARGETS = (0.01, 0.02, 0.03, 0.05, None)
STOPS = (-0.02, -0.03, -0.05, None)
HOLDS = (0, 1, 3)
COSTS = (0.0005, 0.001)
PER_DAY = 30
MIN_TURNOVER = 5e8
MAX_PRICE = 5000
PERIOD_A = (date(2017, 1, 1), date(2021, 12, 31))
PERIOD_B = (date(2022, 1, 1), date(2026, 11, 30))
O, H, L, C, LL = 0, 1, 2, 3, 8


def simulate(prev_close, path, dip, target, stop, hold):
    """``(buy, sell)`` of one trade, ``None`` when the limit did not fill or a bar is missing.

    ``path`` is the bars from the trading day on (``[o, h, l, c, vol, turnover, raw_close, ul, ll]``), at least
    ``hold + 2`` long when a stop on a limit-down close may push the sale to the next open.
    """
    if not path or path[0] is None:
        return None
    day = path[0]
    if dip:
        limit = prev_close * (1 - dip)
        if not day[L] < limit:
            return None
        buy, at_open = min(day[O], limit), False
    else:
        buy, at_open = day[O], True
    up = None if target is None else buy * (1 + target)
    down = None if stop is None else buy * (1 + stop)
    for k in range(hold + 1):
        bar = path[k] if k < len(path) else None
        if bar is None:
            return None
        if k > 0 and down is not None and bar[O] <= down:
            return buy, bar[O]
        if k > 0 and up is not None and bar[O] >= up:
            return buy, bar[O]
        if down is not None and bar[L] <= down:
            if bar[LL]:  # closed at the daily limit down: no sale that day
                after = path[k + 1] if k + 1 < len(path) else None
                return None if after is None else (buy, after[O])
            return buy, down
        if up is not None:
            if k == 0 and not at_open:
                if bar[C] >= up:
                    return buy, up
            elif bar[H] >= up:
                return buy, up
    return buy, path[hold][C]


def net(buy, sell, cost):
    return sell / buy * (1 - cost) / (1 + cost) - 1


def grid():
    return [(d, t, s, h) for d in DIPS for t in TARGETS for s in STOPS for h in HOLDS]


def key(combo):
    d, t, s, h = combo
    return f"d{d:g}_t{'none' if t is None else f'{t:g}'}_s{'none' if s is None else f'{s:g}'}_h{h}"


def sample(codes, day):
    ranked = sorted(codes, key=lambda c: sha256(f"{day}{c}".encode()).hexdigest())
    return ranked[:PER_DAY]


def bootstrap_low(months, rounds=2000, seed=1, point=0.05):
    """Lower ``point`` (5%) of the mean of monthly means, resampling months."""
    values = list(months.values())
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(fmean(rng.choices(values, k=len(values))) for _ in range(rounds))
    return means[int(point * rounds)]


def summarize(trades, cost):
    """``trades`` are ``(day, buy, sell)``."""
    if not trades:
        return dict(n=0)
    r = [net(b, s, cost) for _, b, s in trades]
    months, years = {}, {}
    for (day, _, _), v in zip(trades, r):
        months.setdefault(day.strftime("%Y-%m"), []).append(v)
        years.setdefault(day.year, []).append(v)
    month_means = {m: fmean(v) for m, v in months.items()}
    low = bootstrap_low(month_means)
    return dict(n=len(r), mean_pct=round(100 * fmean(r), 3), win_pct=round(100 * sum(v > 0 for v in r) / len(r), 1),
                worst_pct=round(100 * min(r), 2), p05_pct=round(100 * sorted(r)[len(r) // 20], 2),
                month_low_pct=None if low is None else round(100 * low, 3),
                years_positive=sum(fmean(v) > 0 for v in years.values()), years=len(years))


def replay(root):
    """Every sampled trade of every combination: ``{combo: [(day, buy, sell), ...]}`` and the skipped count."""
    from .swing_data import load

    sessions, bars, masters, _ = load(root)
    window, out, skipped = [], {c: [] for c in grid()}, 0
    combos = grid()
    reach = max(HOLDS) + 2
    for day, rows in bars():
        window.append((day, rows))
        if len(window) < reach + 1:
            continue
        window = window[-(reach + 1):]
        (decided, prev), (trade_day, _) = window[0], window[1]
        if not (PERIOD_A[0] <= trade_day <= PERIOD_B[1]):
            continue
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        for code in sample(eligible, decided):
            path = [r.get(code) for _, r in window[1:]]
            path = [None if b is None or None in b[:4] else b for b in path]
            for combo in combos:
                d, t, s, h = combo
                done = simulate(prev[code][C], path, d, t, s, h)
                if done is None:
                    if d == 0:
                        skipped += 1
                    continue
                out[combo].append((trade_day, *done))
    return out, skipped


def score(trades):
    """The protocol's choice on A and its verdict on B, plus every combination for reference."""
    in_a = lambda x: PERIOD_A[0] <= x[0] <= PERIOD_A[1]
    in_b = lambda x: PERIOD_B[0] <= x[0] <= PERIOD_B[1]
    table = {}
    for combo, rows in trades.items():
        a, b = [x for x in rows if in_a(x)], [x for x in rows if in_b(x)]
        table[key(combo)] = dict(dip=combo[0], target=combo[1], stop=combo[2], hold=combo[3],
                                 A={str(c): summarize(a, c) for c in COSTS}, B={str(c): summarize(b, c) for c in COSTS})
    chosen = {}
    for name, holds in (("day_trade", (0,)), ("mini_swing", (1, 3))):
        pool = [k for k, v in table.items() if v["hold"] in holds and v["A"]["0.0005"]["n"]]
        best = max(pool, key=lambda k: table[k]["A"]["0.0005"]["mean_pct"])
        b = table[best]["B"]["0.0005"]
        ok = (b["n"] and b["mean_pct"] > 0 and b["month_low_pct"] is not None and b["month_low_pct"] > 0
              and b["years_positive"] >= 3)
        chosen[name] = dict(combination=best, A=table[best]["A"]["0.0005"], B=b,
                            verdict="使える" if ok else "差を確認できない（採用しない）")
    return chosen, table


def run(root, out):
    trades, skipped = replay(root)
    chosen, table = score(trades)
    result = dict(version=VERSION, protocol_sha256=Path("docs/analysis/mini-swing/protocol-sha256.txt").read_text().strip()
                  if Path("docs/analysis/mini-swing/protocol-sha256.txt").exists() else None,
                  period_a=[str(d) for d in PERIOD_A], period_b=[str(d) for d in PERIOD_B], per_day=PER_DAY,
                  skipped_missing_bars=skipped, chosen=chosen, combinations=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result


# mini-swing-v1.1 (docs/analysis/mini-swing/protocol-v1.1.md): the plan as actually ordered.
V11 = "mini-swing-v1.1"
V11_TARGET, V11_STOP = 0.03, -0.05
# name: (days the orders stand, counted from the buy day; index of the day sold at the close)
PLANS = {
    "P1": (2, 2),  # the user's steps: orders on days 1-2, market-on-close on day 3
    "P2": (3, 2),  # orders kept on day 3 too
    "P3": (3, 3),  # one more day: orders on days 1-3, market-on-close on day 4
    "P4": (4, 3),  # v1's d0_t0.03_s-0.05_h3
    "P5": (0, 2),  # no orders, day 3's close
    "P6": (0, 3),  # no orders, day 4's close
}


def simulate_plan(path, target, stop, order_days, hold):
    """``(buy, sell, why)`` of one trade bought at day 1's open, ``why`` in target/stop/close; ``None`` on a gap.

    The orders stand on the first ``order_days`` days (index 0 is the buy day); the rest sell at ``path[hold]``'s
    close. The rules inside a day are v1's (the stop first, a limit-down close sells the next open).
    """
    if not path or path[0] is None:
        return None
    buy = path[0][O]
    up, down = buy * (1 + target), buy * (1 + stop)
    for k in range(hold + 1):
        bar = path[k] if k < len(path) else None
        if bar is None:
            return None
        if k >= order_days:
            continue
        if k > 0 and bar[O] <= down:
            return buy, bar[O], "stop"
        if k > 0 and bar[O] >= up:
            return buy, bar[O], "target"
        if bar[L] <= down:
            if bar[LL]:
                after = path[k + 1] if k + 1 < len(path) else None
                return None if after is None else (buy, after[O], "stop")
            return buy, down, "stop"
        if bar[H] >= up:
            return buy, up, "target"
    return buy, path[hold][C], "close"


def replay_plans(root):
    """``{plan: [(day, buy, sell, why), ...]}`` over v1's daily sample."""
    from .swing_data import load

    sessions, bars, masters, _ = load(root)
    window, out = [], {p: [] for p in PLANS}
    reach = max(h for _, h in PLANS.values()) + 2
    for day, rows in bars():
        window.append((day, rows))
        if len(window) < reach + 1:
            continue
        window = window[-(reach + 1):]
        (decided, prev), (trade_day, _) = window[0], window[1]
        if not (PERIOD_A[0] <= trade_day <= PERIOD_B[1]):
            continue
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        for code in sample(eligible, decided):
            path = [r.get(code) for _, r in window[1:]]
            path = [None if b is None or None in b[:4] else b for b in path]
            for name, (orders, hold) in PLANS.items():
                done = simulate_plan(path, V11_TARGET, V11_STOP, orders, hold)
                if done is not None:
                    out[name].append((trade_day, *done))
    return out


def score_plans(trades, v1_reference=None):
    """Each plan's summary on A and B and the protocol's verdicts."""
    in_a = lambda x: PERIOD_A[0] <= x[0] <= PERIOD_A[1]
    in_b = lambda x: PERIOD_B[0] <= x[0] <= PERIOD_B[1]
    table = {}
    for name, rows in trades.items():
        entry = {}
        for label, part in (("A", [x for x in rows if in_a(x)]), ("B", [x for x in rows if in_b(x)])):
            plain = [x[:3] for x in part]
            entry[label] = {str(c): summarize(plain, c) for c in COSTS}
            entry[label]["exits_pct"] = {w: round(100 * sum(x[3] == w for x in part) / len(part), 1) if part else None
                                         for w in ("target", "stop", "close")}
        table[name] = entry
    mean = lambda p, period: table[p][period]["0.0005"].get("mean_pct")
    b1 = table["P1"]["B"]["0.0005"]
    usable = (b1.get("n") and mean("P1", "A") > 0 and mean("P1", "B") > 0 and b1["month_low_pct"] is not None
              and b1["month_low_pct"] > 0 and b1["years_positive"] >= 3)
    verdicts = dict(
        P1="使える" if usable else "差を確認できない（採用しない）",
        deadline="4日目に延ばす方がよい" if all(mean("P3", x) > mean("P1", x) for x in "AB") else "3日目のまま",
        last_day_orders=("最終日も注文を残す方がよい" if all(mean("P2", x) > mean("P1", x) for x in "AB")
                         else "最終日は引けだけ（今の手順のまま）"),
    )
    if v1_reference is not None:
        mine = {x: table["P4"][x]["0.0005"] for x in "AB"}
        verdicts["v1_match"] = all(mine[x]["n"] == v1_reference[x]["0.0005"]["n"]
                                   and mine[x]["mean_pct"] == v1_reference[x]["0.0005"]["mean_pct"] for x in "AB")
    return verdicts, table


def run_v11(root, out):
    trades = replay_plans(root)
    v1_file = Path("docs/analysis/mini-swing/results.json")
    reference = (json.loads(v1_file.read_text(encoding="utf-8"))["combinations"].get("d0_t0.03_s-0.05_h3")
                 if v1_file.exists() else None)
    verdicts, table = score_plans(trades, reference)
    sha = Path("docs/analysis/mini-swing/protocol-v1.1-sha256.txt")
    result = dict(version=V11, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  period_a=[str(d) for d in PERIOD_A], period_b=[str(d) for d in PERIOD_B], per_day=PER_DAY,
                  target=V11_TARGET, stop=V11_STOP,
                  plans={k: dict(order_days=o, close_day=h + 1) for k, (o, h) in PLANS.items()},
                  verdicts=verdicts, results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v1.1.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                                 encoding="utf-8")
    return result


# mini-swing-v2 (docs/analysis/mini-swing/protocol-v2.md): a buy limit just above a recent lower wick, and leaving
# out the stocks with many reported short positions (supply-demand's S3).
V2 = "mini-swing-v2"
WICK_DAYS = (10, 20)
WICK_VOLUME = (False, True)
WICK_OFFSETS = (0.0, 0.005, 0.01)
WICK_SELLS = ("day", "swing", "swing_wick")
VOLUME_TIMES = 1.5
AVERAGE_DAYS = 20
WICK_MIN = 0.01  # the wick is at least 1% of the close
NEAR, FAR = 0.995, 0.85  # the support lies between 0.5% and 15% below the decision day's close
WICK_STOP = 0.99
S3_FIRST = date(2017, 4, 1)  # 90 days of reports after the first file (2016-12-06)
S3_TOP = 0.8
TREND_DAYS = 20


def wick_combos():
    return [(n, v, o, s) for n in WICK_DAYS for v in WICK_VOLUME for o in WICK_OFFSETS for s in WICK_SELLS]


def wick_key(combo):
    n, v, o, s = combo
    return f"n{n}_{'vol' if v else 'any'}_o{o:g}_{s}"


def support(history, days, volume):
    """The highest lower-wick low of the last ``days`` bars that lies 0.5–15% below the last close, or ``None``.

    ``history`` ends at the decision day and holds at least ``AVERAGE_DAYS`` bars (``None`` where missing).
    """
    last = history[-1]
    if last is None:
        return None
    close = last[C]
    turnover = [b[5] for b in history[-AVERAGE_DAYS:] if b is not None and b[5]]
    average = fmean(turnover) if turnover else None
    best = None
    for bar in history[-days:]:
        if bar is None or None in bar[:4]:
            continue
        wick = min(bar[O], bar[C]) - bar[L]
        if wick <= 0 or wick < abs(bar[C] - bar[O]) or wick < WICK_MIN * bar[C]:
            continue
        if volume and (average is None or not bar[5] or bar[5] < VOLUME_TIMES * average):
            continue
        if FAR * close <= bar[L] < NEAR * close and (best is None or bar[L] > best):
            best = bar[L]
    return best


def simulate_order(path, limit, order_days, hold, stop_at=None, target=V11_TARGET, stop=V11_STOP):
    """``(buy, sell, why)`` of one trade, ``None`` when the limit did not fill or a bar is missing.

    ``limit`` ``None`` buys day 1's open. ``hold`` 0 sells day 1's close with no orders (the day trade); otherwise the
    target and the stop stand on the first ``order_days`` days and the rest sell at ``path[hold]``'s close, as in
    ``simulate_plan``. ``stop_at`` is a stop price fixed in advance (else ``buy × (1 + stop)``); one above the
    purchase (a gap below it) sells at the purchase price on the fill day.
    """
    if not path or path[0] is None:
        return None
    day = path[0]
    if limit is None:
        buy, at_open = day[O], True
    else:
        if not day[L] < limit:
            return None
        buy, at_open = min(day[O], limit), False
    if hold == 0:
        return buy, day[C], "close"
    up = buy * (1 + target)
    down = min(stop_at, buy) if stop_at is not None else buy * (1 + stop)
    for k in range(hold + 1):
        bar = path[k] if k < len(path) else None
        if bar is None:
            return None
        if k >= order_days:
            continue
        if k > 0 and bar[O] <= down:
            return buy, bar[O], "stop"
        if k > 0 and bar[O] >= up:
            return buy, bar[O], "target"
        if bar[L] <= down:
            if bar[LL]:
                after = path[k + 1] if k + 1 < len(path) else None
                return None if after is None else (buy, after[O], "stop")
            return buy, down, "stop"
        if k == 0 and not at_open:
            if bar[C] >= up:
                return buy, up, "target"
        elif bar[H] >= up:
            return buy, up, "target"
    return buy, path[hold][C], "close"


def wick_trade(path, close, low, offset, sell, base=None):
    """One wick (or, with ``base``, same-depth control) trade: the limit is ``low × (1 + offset)``.

    For the control, ``base`` is the control stock's decision-day close: the limit keeps the wick trade's depth below
    the close and the wick stop keeps its distance below the limit.
    """
    limit = low * (1 + offset)
    if limit >= NEAR * close:
        return None
    stop_at = low * WICK_STOP
    if base is not None:
        limit = base * limit / close
        stop_at = limit * WICK_STOP / (1 + offset)
    order_days, hold = PLANS["P1"]
    if sell == "day":
        return simulate_order(path, limit, 0, 0)
    return simulate_order(path, limit, order_days, hold, stop_at if sell == "swing_wick" else None)


def short_flags(eligible, reported):
    """Codes left out by the main form (S3 > 0 and at or above the 80% point) and by the reference form (S3 > 0)."""
    values = sorted(reported.get(c, 0.0) for c in eligible)
    if not values:
        return set(), set()
    cut = values[int(S3_TOP * len(values))] if int(S3_TOP * len(values)) < len(values) else values[-1]
    top = {c for c in eligible if reported.get(c, 0.0) > 0 and reported.get(c, 0.0) >= cut}
    return top, {c for c in eligible if reported.get(c, 0.0) > 0}


def replay_v2(root, supply_root):
    """Trades of every strategy: ``{name: [(day, buy, sell, why, top, any, falling), ...]}``.

    Names: ``P1_open`` and ``day_open`` (bought at the open), each wick combination's key, and ``ctl:`` + key for
    its same-depth control. ``top``/``any`` say whether the stock is left out by S3; ``falling`` whether TOPIX fell
    over the 20 sessions before the decision.
    """
    from collections import deque

    from . import supply_data
    from .supply_backtest import ShortReports
    from .swing_data import load

    sessions, bars, masters, topix = load(root)
    shorts = ShortReports(strict=True)
    combos = wick_combos()
    out = {"P1_open": [], "day_open": []}
    for combo in combos:
        out[wick_key(combo)] = []
        out["ctl:" + wick_key(combo)] = []
    reach = PLANS["P1"][1] + 2
    window = deque(maxlen=AVERAGE_DAYS + reach)
    closes = deque(maxlen=TREND_DAYS + 1)
    for day, rows in bars():
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        if len(window) < window.maxlen:
            continue
        decided, prev = window[AVERAGE_DAYS - 1]
        trade_day = window[AVERAGE_DAYS][0]
        index = topix.get(decided)
        if index:
            closes.append(index[1])
        reported = shorts.totals(decided)  # every session in order, as the strict reports require
        if not (PERIOD_A[0] <= trade_day <= PERIOD_B[1]):
            continue
        falling = len(closes) == closes.maxlen and closes[-1] < closes[0]
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        top, anyone = short_flags(eligible, reported)
        chosen = sample(eligible, decided)
        clean = lambda b: None if b is None or None in b[:4] else b
        paths = {c: [clean(r.get(c)) for _, r in list(window)[AVERAGE_DAYS:]] for c in chosen}
        histories = {c: [clean(r.get(c)) for _, r in list(window)[:AVERAGE_DAYS]] for c in chosen}
        flags = lambda c: (c in top, c in anyone, falling)
        order_days, hold = PLANS["P1"]
        for i, code in enumerate(chosen):
            path = paths[code]
            for name, done in (("P1_open", simulate_order(path, None, order_days, hold)),
                               ("day_open", simulate_order(path, None, 0, 0))):
                if done is not None:
                    out[name].append((trade_day, *done, *flags(code)))
            partner = chosen[(i + 1) % len(chosen)]
            close, base = prev[code][C], prev[partner][C]
            for n in WICK_DAYS:
                for v in WICK_VOLUME:
                    low = support(histories[code], n, v)
                    if low is None:
                        continue
                    for o in WICK_OFFSETS:
                        for s in WICK_SELLS:
                            name = wick_key((n, v, o, s))
                            done = wick_trade(path, close, low, o, s)
                            if done is not None:
                                out[name].append((trade_day, *done, *flags(code)))
                            if limit_ok(low, o, close) and partner != code:
                                done = wick_trade(paths[partner], close, low, o, s, base=base)
                                if done is not None:
                                    out["ctl:" + name].append((trade_day, *done, *flags(partner)))
    return out


def limit_ok(low, offset, close):
    return low * (1 + offset) < NEAR * close


def month_means(rows, cost):
    months = {}
    for row in rows:
        months.setdefault(row[0].strftime("%Y-%m"), []).append(net(row[1], row[2], cost))
    return {m: fmean(v) for m, v in months.items()}


def difference(rows, base, cost):
    """Monthly ``mean(rows) − mean(base)`` (months with both), its mean, bootstrap low and positive years."""
    mine, theirs = month_means(rows, cost), month_means(base, cost)
    diffs = {m: mine[m] - theirs[m] for m in mine if m in theirs}
    if not diffs:
        return dict(months=0)
    years = {}
    for row in rows:
        years.setdefault(row[0].year, []).append(net(row[1], row[2], cost))
    other = {}
    for row in base:
        other.setdefault(row[0].year, []).append(net(row[1], row[2], cost))
    year_diffs = {y: fmean(v) - fmean(other[y]) for y, v in years.items() if y in other}
    low = bootstrap_low(diffs)
    return dict(months=len(diffs), mean_pct=round(100 * fmean(diffs.values()), 3),
                month_low_pct=None if low is None else round(100 * low, 3),
                years_positive=sum(v > 0 for v in year_diffs.values()), years=len(year_diffs),
                by_year_pct={str(y): round(100 * v, 3) for y, v in sorted(year_diffs.items())})


def periods(rows, a_first=PERIOD_A[0]):
    return ([r for r in rows if a_first <= r[0] <= PERIOD_A[1]], [r for r in rows if PERIOD_B[0] <= r[0] <= PERIOD_B[1]])


def describe(rows):
    entry = {str(c): summarize([r[:3] for r in rows], c) for c in COSTS}
    entry["exits_pct"] = {w: round(100 * sum(r[3] == w for r in rows) / len(rows), 1) if rows else None
                          for w in ("target", "stop", "close")}
    return entry


def usable(s):
    return bool(s.get("n")) and s["n"] >= 300 and s["mean_pct"] > 0 and s["month_low_pct"] is not None \
        and s["month_low_pct"] > 0 and s["years_positive"] >= 3


def score_v2(trades, v11_reference=None):
    """The protocol's choices and verdicts for the wick limit and the S3 exclusion."""
    cost = "0.0005"
    wick = {}
    for combo in wick_combos():
        name = wick_key(combo)
        a, b = periods(trades[name])
        ca, cb = periods(trades["ctl:" + name])
        wick[name] = dict(days=combo[0], volume=combo[1], offset=combo[2], sell=combo[3],
                          A=describe(a), B=describe(b), control_A=describe(ca), control_B=describe(cb),
                          vs_control_A=difference(a, ca, float(cost)), vs_control_B=difference(b, cb, float(cost)))
    chosen = {}
    for label, sells in (("day_trade", ("day",)), ("mini_swing", ("swing", "swing_wick"))):
        pool = [k for k, v in wick.items() if v["sell"] in sells and v["A"][cost].get("n")]
        best = max(pool, key=lambda k: wick[k]["A"][cost]["mean_pct"])
        b, vs = wick[best]["B"][cost], wick[best]["vs_control_B"]
        works = usable(b)
        placed = bool(vs.get("months")) and vs["mean_pct"] > 0 and vs["month_low_pct"] is not None \
            and vs["month_low_pct"] > 0
        chosen[label] = dict(combination=best, A=wick[best]["A"][cost], B=b, vs_control_B=vs,
                             usable="使える" if works else "差を確認できない（採用しない）",
                             wick_position=("ヒゲの位置に意味がある" if placed else
                                            "ヒゲの位置の効果は確認できない"))

    shorts = {}
    for name in ("P1_open", "day_open", chosen["day_trade"]["combination"], chosen["mini_swing"]["combination"]):
        a, b = periods(trades[name], S3_FIRST)
        entry = dict(all_A=describe(a), all_B=describe(b))
        for form, flag in (("top20", 4), ("any", 5)):
            ka, kb = [r for r in a if not r[flag]], [r for r in b if not r[flag]]
            entry[form] = dict(kept_A=describe(ka), kept_B=describe(kb), left_out_B_n=len(b) - len(kb),
                               vs_all_A=difference(ka, a, float(cost)), vs_all_B=difference(kb, b, float(cost)),
                               falling_B=difference([r for r in kb if r[6]], [r for r in b if r[6]], float(cost)),
                               rising_B=difference([r for r in kb if not r[6]], [r for r in b if not r[6]],
                                                   float(cost)))
        shorts[name] = entry
    main = shorts["P1_open"]["top20"]
    mean = lambda part: main[f"kept_{part}"][cost]["mean_pct"]
    base = lambda part: shorts["P1_open"][f"all_{part}"][cost]["mean_pct"]
    vs = main["vs_all_B"]
    better = (all(mean(x) > base(x) for x in "AB") and vs.get("month_low_pct") is not None
              and vs["month_low_pct"] > 0 and vs["years_positive"] >= 3)
    verdicts = dict(
        wick=chosen,
        short_exclusion=dict(better="外すと良くなる" if better else "差を確認できない（採用しない）",
                             kept_usable="除外後も使える" if usable(main["kept_B"][cost]) else "除外後も使えるとは言えない"),
    )
    if v11_reference is not None:
        _, b = periods(trades["P1_open"])
        mine = summarize([r[:3] for r in b], float(cost))
        verdicts["v11_match"] = mine["n"] == v11_reference["n"] and mine["mean_pct"] == v11_reference["mean_pct"]
    return verdicts, wick, shorts


def run_v2(root, out, supply_root="data/supply"):
    trades = replay_v2(root, supply_root)
    v11 = Path("docs/analysis/mini-swing/results-v1.1.json")
    reference = json.loads(v11.read_text(encoding="utf-8"))["results"]["P1"]["B"]["0.0005"] if v11.exists() else None
    verdicts, wick, shorts = score_v2(trades, reference)
    sha = Path("docs/analysis/mini-swing/protocol-v2-sha256.txt")
    result = dict(version=V2, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  period_a=[str(d) for d in PERIOD_A], period_b=[str(d) for d in PERIOD_B], s3_first=str(S3_FIRST),
                  per_day=PER_DAY, verdicts=verdicts, wick=wick, short_exclusion=shorts)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v2.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result


# mini-swing-v3 (docs/analysis/mini-swing/protocol-v3.md): leaving out the candidates whose results are expected
# while held, on top of v2's S3 exclusion.
V3 = "mini-swing-v3"
V3_A_FIRST = date(2018, 1, 1)
DECISION_CUT = (17, 0)
LAST_SALE = (15, 30)
OVERDUE_DAYS = 30


def earnings_flags(reports, decided, first, last, estimate=None):
    """``(main, scheduled_only, actual, estimated_date)`` for a stock bought on ``first`` and held until ``last``.

    ``reports`` are the stock's parsed financial summaries (any publication time); only those out by 17:00 on
    ``decided`` feed the estimate (``stockpilot.valuation.next_earnings``). ``actual`` (hindsight) says whether a
    statement came out after that cut and by 15:30 on ``last``.
    """
    from datetime import datetime, time, timedelta

    from .market import JAPAN
    from .valuation import next_earnings, statements

    zone = JAPAN.timezone
    cut = datetime.combine(decided, time(*DECISION_CUT), zone)
    end = datetime.combine(last, time(*LAST_SALE), zone)
    known = [r for r in reports if r.published_at <= cut]
    actual = any(cut < r.published_at <= end for r in statements(reports))
    if estimate is None:
        estimate = next_earnings(known, decided).get("estimated_date") if known else None
    if estimate is None:
        return False, False, actual, None
    scheduled = first <= estimate <= last
    overdue = decided - timedelta(days=OVERDUE_DAYS) <= estimate <= decided
    return scheduled or overdue, scheduled, actual, estimate


def replay_v3(root, supply_root):
    """``{"P1_open": [...], "day_open": [...]}`` rows ``(day, buy, sell, why, s3_top, main, scheduled, actual)``.

    For the day trade the holding is day 1 only, so the flags use day 1 as the last day (and no overdue estimate
    leaves it out: only ``scheduled``).
    """
    from collections import deque

    from . import supply_data
    from .jquants import JQuantsMarketData
    from .market import MarketDataError
    from .supply_backtest import ShortReports
    from .swing_data import load

    sessions, bars, masters, _ = load(root)
    shorts = ShortReports(strict=True)
    reports = {}
    out = {"P1_open": [], "day_open": []}
    order_days, hold = PLANS["P1"]
    reach = hold + 2
    window = deque(maxlen=AVERAGE_DAYS + reach)
    for day, rows in bars():
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        for row in supply_data.read(supply_root, "fins_summary", day) or []:
            if "FinancialStatements" not in (row.get("DocType") or ""):
                continue
            try:
                reports.setdefault(row["Code"], []).append(JQuantsMarketData.parse_summary(row))
            except (MarketDataError, KeyError):
                continue
        if len(window) < window.maxlen:
            continue
        decided, prev = window[AVERAGE_DAYS - 1]
        held = [d for d, _ in list(window)[AVERAGE_DAYS:AVERAGE_DAYS + hold + 1]]
        trade_day = held[0]
        reported = shorts.totals(decided)
        if not (V3_A_FIRST <= trade_day <= PERIOD_B[1]):
            continue
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        top, _ = short_flags(eligible, reported)
        for code in sample(eligible, decided):
            path = [r.get(code) for _, r in list(window)[AVERAGE_DAYS:]]
            path = [None if b is None or None in b[:4] else b for b in path]
            mine = reports.get(code, [])
            swing = earnings_flags(mine, decided, held[0], held[-1])
            done = simulate_order(path, None, order_days, hold)
            if done is not None:
                out["P1_open"].append((trade_day, *done, code in top, *swing[:3]))
            one = earnings_flags(mine, decided, held[0], held[0], estimate=swing[3])
            done = simulate_order(path, None, 0, 0)
            if done is not None:
                out["day_open"].append((trade_day, *done, code in top, one[1], one[1], one[2]))
    return out


def score_v3(trades, v2_reference=None):
    cost = "0.0005"
    c = float(cost)
    result = {}
    for name, s3_first in (("P1_open_s3", True), ("P1_open", False), ("day_open", False)):
        rows = trades["day_open" if name == "day_open" else "P1_open"]
        if s3_first:
            rows = [r for r in rows if not r[4]]
        a, b = periods(rows, V3_A_FIRST)
        entry = dict(before_A=describe(a), before_B=describe(b))
        for form, flag in (("main", 5), ("scheduled", 6), ("actual_hindsight", 7)):
            ka, kb = [r for r in a if not r[flag]], [r for r in b if not r[flag]]
            xa, xb = [r for r in a if r[flag]], [r for r in b if r[flag]]
            entry[form] = dict(kept_A=describe(ka), kept_B=describe(kb), left_out_A=describe(xa),
                               left_out_B=describe(xb), vs_before_A=difference(ka, a, c),
                               vs_before_B=difference(kb, b, c))
        flagged = [r for r in a + b if r[5]]
        actual = [r for r in a + b if r[7]]
        entry["estimate_check"] = dict(
            main_flagged=len(flagged), actual=len(actual),
            flagged_with_actual_pct=round(100 * sum(r[7] for r in flagged) / len(flagged), 1) if flagged else None,
            actual_caught_pct=round(100 * sum(r[5] for r in actual) / len(actual), 1) if actual else None)
        result[name] = entry
    main = result["P1_open_s3"]
    mean = lambda part: main["main"][f"kept_{part}"][cost]["mean_pct"]
    base = lambda part: main[f"before_{part}"][cost]["mean_pct"]
    vs = main["main"]["vs_before_B"]
    better = (all(mean(x) > base(x) for x in "AB") and vs.get("month_low_pct") is not None
              and vs["month_low_pct"] > 0 and vs["years_positive"] >= 3)
    verdicts = dict(earnings_exclusion="外すと良くなる" if better else "差を確認できない（採用しない）")
    if v2_reference is not None:
        b_all = summarize([r[:3] for r in periods(trades["P1_open"], V3_A_FIRST)[1]], c)
        b_s3 = summarize([r[:3] for r in periods(trades["P1_open"], V3_A_FIRST)[1] if not r[4]], c)
        ref_all, ref_s3 = v2_reference["all_B"][cost], v2_reference["top20"]["kept_B"][cost]
        verdicts["v2_match"] = (b_all["n"], b_all["mean_pct"], b_s3["n"], b_s3["mean_pct"]) == \
            (ref_all["n"], ref_all["mean_pct"], ref_s3["n"], ref_s3["mean_pct"])
    return verdicts, result


def run_v3(root, out, supply_root="data/supply"):
    trades = replay_v3(root, supply_root)
    v2 = Path("docs/analysis/mini-swing/results-v2.json")
    reference = json.loads(v2.read_text(encoding="utf-8"))["short_exclusion"]["P1_open"] if v2.exists() else None
    verdicts, table = score_v3(trades, reference)
    sha = Path("docs/analysis/mini-swing/protocol-v3-sha256.txt")
    result = dict(version=V3, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  period_a=[str(V3_A_FIRST), str(PERIOD_A[1])], period_b=[str(d) for d in PERIOD_B],
                  per_day=PER_DAY, overdue_days=OVERDUE_DAYS, verdicts=verdicts, results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v3.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result


# mini-swing-v4 (docs/analysis/mini-swing/protocol-v4.md): only the stocks of the strongest sectors, on top of v2's
# S3 exclusion.
V4 = "mini-swing-v4"
SECTOR_DAYS = (5, 20)
SECTOR_TOP = 5
SECTOR_MIN = 5
NO_SECTOR = "9999"


def sector_ranks(now, before, sectors, common):
    """Sectors in order of their equal-weight return from ``before`` to ``now`` (``{code: bar}`` each).

    Only common stocks with a close on both days count; a sector with fewer than ``SECTOR_MIN`` of them is not
    ranked, nor are "9999" and codes missing from ``sectors``.
    """
    returns = {}
    for code, bar in now.items():
        old = before.get(code)
        sector = sectors.get(code)
        if code not in common or not sector or sector == NO_SECTOR or not bar or not old or not bar[C] or not old[C]:
            continue
        returns.setdefault(sector, []).append(bar[C] / old[C] - 1)
    means = {s: fmean(v) for s, v in returns.items() if len(v) >= SECTOR_MIN}
    return sorted(means, key=lambda s: (-means[s], s))


def replay_v4(root, supply_root):
    """``{"P1_open": [...], "day_open": [...]}`` rows ``(day, buy, sell, why, s3_top, top5_5, top5_20, bottom5_5)``."""
    from collections import deque

    from . import supply_data
    from .supply_backtest import ShortReports, read_sectors
    from .swing_data import load

    sessions, bars, masters, _ = load(root)
    shorts = ShortReports(strict=True)
    out = {"P1_open": [], "day_open": []}
    order_days, hold = PLANS["P1"]
    history = max(SECTOR_DAYS) + 1
    window = deque(maxlen=history + hold + 2)
    sector_cache = {}
    for day, rows in bars():
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        if len(window) < window.maxlen:
            continue
        frames = list(window)
        decided, prev = frames[history - 1]
        trade_day = frames[history][0]
        reported = shorts.totals(decided)
        if not (PERIOD_A[0] <= trade_day <= PERIOD_B[1]):
            continue
        month = f"{decided:%Y-%m}"
        if month not in sector_cache:
            sector_cache[month] = read_sectors(supply_root, decided)
        sectors, common = sector_cache[month], masters.get(month, {})
        order = {k: sector_ranks(prev, frames[history - 1 - k][1], sectors, common) for k in SECTOR_DAYS}
        top = {k: set(order[k][:SECTOR_TOP]) for k in SECTOR_DAYS}
        bottom5 = set(order[5][-SECTOR_TOP:])
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        s3_top, _ = short_flags(eligible, reported)
        for code in sample(eligible, decided):
            path = [r.get(code) for _, r in frames[history:]]
            path = [None if b is None or None in b[:4] else b for b in path]
            sector = sectors.get(code)
            flags = (code in s3_top, sector in top[5], sector in top[20], sector in bottom5)
            for name, done in (("P1_open", simulate_order(path, None, order_days, hold)),
                               ("day_open", simulate_order(path, None, 0, 0))):
                if done is not None:
                    out[name].append((trade_day, *done, *flags))
    return out


def score_v4(trades, v2_reference=None):
    cost = "0.0005"
    c = float(cost)
    result = {}
    for name, s3_first in (("P1_open_s3", True), ("P1_open", False), ("day_open", False)):
        rows = trades["day_open" if name == "day_open" else "P1_open"]
        if s3_first:
            rows = [r for r in rows if not r[4]]
        a, b = periods(rows)
        entry = dict(before_A=describe(a), before_B=describe(b))
        for form, flag in (("top5_5d", 5), ("top5_20d", 6), ("bottom5_5d", 7)):
            ka, kb = [r for r in a if r[flag]], [r for r in b if r[flag]]
            entry[form] = dict(kept_A=describe(ka), kept_B=describe(kb),
                               vs_before_A=difference(ka, a, c), vs_before_B=difference(kb, b, c))
        result[name] = entry
    main = result["P1_open_s3"]["top5_5d"]
    mean = lambda part: main[f"kept_{part}"][cost]["mean_pct"]
    base = lambda part: result["P1_open_s3"][f"before_{part}"][cost]["mean_pct"]
    vs = main["vs_before_B"]
    better = (all(mean(x) > base(x) for x in "AB") and vs.get("month_low_pct") is not None
              and vs["month_low_pct"] > 0 and vs["years_positive"] >= 3)
    kept = main["kept_B"][cost]
    works = bool(kept.get("n")) and kept["mean_pct"] > 0 and kept["month_low_pct"] is not None \
        and kept["month_low_pct"] > 0 and kept["years_positive"] >= 3
    verdicts = dict(sector_filter="絞ると良くなる" if better else "差を確認できない（採用しない）",
                    kept_usable="絞った後は使える" if works else "絞った後も使えるとは言えない")
    if v2_reference is not None:
        b = periods(trades["P1_open"])[1]
        b_all = summarize([r[:3] for r in b], c)
        b_s3 = summarize([r[:3] for r in b if not r[4]], c)
        ref_all, ref_s3 = v2_reference["all_B"][cost], v2_reference["top20"]["kept_B"][cost]
        verdicts["v2_match"] = (b_all["n"], b_all["mean_pct"], b_s3["n"], b_s3["mean_pct"]) == \
            (ref_all["n"], ref_all["mean_pct"], ref_s3["n"], ref_s3["mean_pct"])
    return verdicts, result


def run_v4(root, out, supply_root="data/supply"):
    trades = replay_v4(root, supply_root)
    v2 = Path("docs/analysis/mini-swing/results-v2.json")
    reference = json.loads(v2.read_text(encoding="utf-8"))["short_exclusion"]["P1_open"] if v2.exists() else None
    verdicts, table = score_v4(trades, reference)
    sha = Path("docs/analysis/mini-swing/protocol-v4-sha256.txt")
    result = dict(version=V4, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  period_a=[str(d) for d in PERIOD_A], period_b=[str(d) for d in PERIOD_B], per_day=PER_DAY,
                  sector_days=list(SECTOR_DAYS), sector_top=SECTOR_TOP, verdicts=verdicts, results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v4.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result


V5 = "mini-swing-v5"
V5_DROP = -2.0
V5_LIMIT = 0.99  # the reference limit: 1% under the decision day's close


def replay_v5(root, supply_root, nights):
    """``{name: [(day, buy, sell, why, s3_top, us change), ...]}`` for P1/day trades at the open and at a -1% limit.

    ``nights`` is ``us_overnight.Nights``: the change of the last S&P 500 session before the buy day."""
    from collections import deque

    from . import supply_data
    from .supply_backtest import ShortReports
    from .swing_data import load

    sessions, bars, masters, _ = load(root)
    shorts = ShortReports(strict=True)
    names = ("P1_open", "day_open", "P1_limit1", "day_limit1")
    out = {n: [] for n in names}
    order_days, hold = PLANS["P1"]
    window = deque(maxlen=hold + 2)
    for day, rows in bars():
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        if len(window) < window.maxlen:
            continue
        frames = list(window)
        decided, prev = frames[0]
        trade_day = frames[1][0]
        reported = shorts.totals(decided)
        if not (PERIOD_A[0] <= trade_day <= PERIOD_B[1]):
            continue
        us = nights.before(trade_day)
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        s3_top, _ = short_flags(eligible, reported)
        for code in sample(eligible, decided):
            path = [r.get(code) for _, r in frames[1:]]
            path = [None if b is None or None in b[:4] else b for b in path]
            limit = prev[code][C] * V5_LIMIT
            for name, done in (("P1_open", simulate_order(path, None, order_days, hold)),
                               ("day_open", simulate_order(path, None, 0, 0)),
                               ("P1_limit1", simulate_order(path, limit, order_days, hold)),
                               ("day_limit1", simulate_order(path, limit, 0, 0))):
                if done is not None:
                    out[name].append((trade_day, *done, code in s3_top, us))
    return out


def score_v5(trades, v2_reference=None):
    cost = "0.0005"
    c = float(cost)
    result = {}
    for name, rows in trades.items():
        rows = [r for r in rows if not r[4] and r[5] is not None]
        a, b = periods(rows)
        entry = dict(all_A=describe(a), all_B=describe(b))
        for form, test in (("drop2", lambda u: u <= V5_DROP), ("drop1", lambda u: u <= -1.0),
                           ("rise2", lambda u: u >= 2.0)):
            fa, fb = [r for r in a if test(r[5])], [r for r in b if test(r[5])]
            oa, ob = [r for r in a if not test(r[5])], [r for r in b if not test(r[5])]
            entry[form] = dict(flagged_A=describe(fa), flagged_B=describe(fb), other_A=describe(oa),
                               other_B=describe(ob), other_minus_flagged_B=difference(ob, fb, c),
                               flagged_minus_other_B=difference(fb, ob, c),
                               other_minus_flagged_A=difference(oa, fa, c))
        result[name] = entry
    verdicts = {}
    for name in ("P1_open", "day_open"):
        e = result[name]["drop2"]
        mean = lambda part, side: e[f"{side}_{part}"][cost].get("mean_pct")
        worse = e["other_minus_flagged_B"]
        better = e["flagged_minus_other_B"]
        skip = (all(mean(x, "flagged") < mean(x, "other") for x in "AB") and worse.get("month_low_pct") is not None
                and worse["month_low_pct"] > 0 and mean("B", "flagged") < 0)
        good = (all(mean(x, "flagged") > mean(x, "other") for x in "AB") and better.get("month_low_pct") is not None
                and better["month_low_pct"] > 0 and mean("B", "flagged") > 0)
        verdicts[name] = ("見送ると良くなる" if skip else "下げの朝の方が良い（観察。新しい手順には使わない）" if good
                          else "差を確認できない（いつも通り、見送らない）")
    if v2_reference is not None:
        b = periods([r for r in trades["P1_open"] if r[5] is not None])[1]
        b_s3 = summarize([r[:3] for r in b if not r[4]], c)
        ref = v2_reference["top20"]["kept_B"][cost]
        b_all_known = summarize([r[:3] for r in periods(trades["P1_open"])[1] if not r[4]], c)
        verdicts["v2_match"] = (b_all_known["n"], b_all_known["mean_pct"]) == (ref["n"], ref["mean_pct"])
        verdicts["without_us_night_B"] = b_all_known["n"] - b_s3["n"]
    return verdicts, result


def run_v5(root, out, supply_root="data/supply"):
    from . import us_overnight

    closes, digest = us_overnight.spx()
    trades = replay_v5(root, supply_root, us_overnight.Nights(us_overnight.changes(closes)))
    v2 = Path("docs/analysis/mini-swing/results-v2.json")
    reference = json.loads(v2.read_text(encoding="utf-8"))["short_exclusion"]["P1_open"] if v2.exists() else None
    verdicts, table = score_v5(trades, reference)
    sha = Path("docs/analysis/mini-swing/protocol-v5-sha256.txt")
    result = dict(version=V5, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  spx_sha256=digest, spx_last=str(max(closes)), period_a=[str(d) for d in PERIOD_A],
                  period_b=[str(d) for d in PERIOD_B], per_day=PER_DAY, drop_pct=V5_DROP, verdicts=verdicts,
                  results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v5.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result


V6 = "mini-swing-v6"
V6_DEPTHS = (0.005, 0.01, 0.02, 0.03)
V6_LOOKBACK = 60
V6_FILL_MIN = 0.4
V6_FIXED = 0.01
V6_SMA = 20
V6_PICK = 4
V6_TICKS = ((3000, 1), (5000, 5), (30000, 10), (50000, 50), (300000, 100))


def tick_floor(price):
    """Down to the TSE standard tick (the page's ``watch_page.tick_floor``)."""
    step = next((t for top, t in V6_TICKS if price <= top), 1000)
    return (int(price + 1e-9) // step) * step


def limit_price(bar, depth):
    """The limit ``depth`` under ``bar``'s close, rounded down to the tick in that day's yen, on the adjusted basis."""
    scale = bar[6] / bar[C] if bar[6] and bar[C] else 1.0
    return tick_floor(bar[6] * (1 - depth)) / scale if bar[6] else bar[C] * (1 - depth)


def page_depth(history, fill_min=V6_FILL_MIN):
    """The page's depth from the last ``V6_LOOKBACK`` (close, next low) pairs; None without 60 pairs."""
    pairs = list(zip(history[:-1], history[1:]))[-V6_LOOKBACK:]
    if len(pairs) < V6_LOOKBACK or any(a is None or b is None for a, b in pairs):
        return None
    usable = [d for d in V6_DEPTHS
              if sum(nxt[L] < limit_price(now, d) for now, nxt in pairs) / len(pairs) >= fill_min]
    return usable[-1] if usable else V6_DEPTHS[0]


def boj_dates(path="docs/analysis/mini-swing/boj-dates-2017-2026.json"):
    return {date.fromisoformat(d) for d in json.loads(Path(path).read_text(encoding="utf-8"))["dates"]}


def replay_v6(root, supply_root, boj, first=PERIOD_A[0], last=PERIOD_B[1]):
    """Rows for the three parts, for trades bought from ``first`` to ``last`` (v6's periods by default).

    ``limit``: ``(day, kind, page result, fixed result, depth)`` per below-average stock, a result being
    ``(buy, sell, why)`` or None when the limit did not fill. ``order``: per day, ``[(code, gap, P1, day)]`` of the
    below-average stocks in hash order. ``boj``: ``(day, buy, sell, why, s3_top, buy day is a decision day,
    a decision day while held)`` for P1_open and day_open."""
    from collections import deque

    from . import supply_data
    from .supply_backtest import ShortReports
    from .swing_data import load

    _, bars, masters, _ = load(root)
    shorts = ShortReports(strict=True)
    order_days, hold = PLANS["P1"]
    out = dict(limit=[], order={}, boj={"P1_open": [], "day_open": []})
    back = V6_LOOKBACK + 1
    window = deque(maxlen=back + hold + 1)
    for day, rows in bars():
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        if len(window) < window.maxlen:
            continue
        frames = list(window)
        decided, prev = frames[back - 1]
        trade_days = [d for d, _ in frames[back:]]
        trade_day = trade_days[0]
        if not (first <= trade_day <= last):
            continue
        reported = shorts.totals(decided)
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        s3_top, _ = short_flags(eligible, reported)
        on_buy, while_held = trade_day in boj, any(d in boj for d in trade_days)
        pool = []
        for code in sample(eligible, decided):
            path = [r.get(code) for _, r in frames[back:]]
            path = [None if b is None or None in b[:4] else b for b in path]
            p1, d0 = simulate_order(path, None, order_days, hold), simulate_order(path, None, 0, 0)
            for name, done in (("P1_open", p1), ("day_open", d0)):
                if done is not None:
                    out["boj"][name].append((trade_day, *done, code in s3_top, on_buy, while_held))
            if code in s3_top:
                continue
            history = [r.get(code) for _, r in frames[:back]]
            history = [None if b is None or None in b[:4] else b for b in history]
            closes = [b[C] for b in history[-V6_SMA:] if b is not None]
            if len(closes) < V6_SMA:
                continue
            gap = prev[code][C] / fmean(closes) - 1
            if gap >= 0:
                continue
            pool.append((code, gap, p1, d0))
            depth = page_depth(history)
            if depth is None:
                continue
            page, fixed = limit_price(prev[code], depth), limit_price(prev[code], V6_FIXED)
            for kind, args in (("P1", (order_days, hold)), ("day", (0, 0))):
                out["limit"].append((trade_day, kind, simulate_order(path, page, *args),
                                     simulate_order(path, fixed, *args), depth))
        out["order"][trade_day] = pool
    return out


def value_stats(rows):
    """``rows`` are ``(day, value)``: n, mean, monthly bootstrap low, positive years."""
    if not rows:
        return dict(n=0)
    months, years = {}, {}
    for d, v in rows:
        months.setdefault(d.strftime("%Y-%m"), []).append(v)
        years.setdefault(d.year, []).append(v)
    low = bootstrap_low({m: fmean(v) for m, v in months.items()})
    return dict(n=len(rows), mean_pct=round(100 * fmean(v for _, v in rows), 3),
                month_low_pct=None if low is None else round(100 * low, 3),
                years_positive=sum(fmean(v) > 0 for v in years.values()), years=len(years))


def value_difference(mine, theirs):
    """Monthly ``mean(mine) − mean(theirs)`` over months with both: mean, bootstrap low, years better."""
    group = lambda rows, key: {k: fmean(v) for k, v in _group(rows, key).items()}
    m, t = group(mine, lambda d: d.strftime("%Y-%m")), group(theirs, lambda d: d.strftime("%Y-%m"))
    diffs = {k: m[k] - t[k] for k in m if k in t}
    if not diffs:
        return dict(months=0)
    ym, yt = group(mine, lambda d: d.year), group(theirs, lambda d: d.year)
    years = {y: ym[y] - yt[y] for y in ym if y in yt}
    low = bootstrap_low(diffs)
    return dict(months=len(diffs), mean_pct=round(100 * fmean(diffs.values()), 3),
                month_low_pct=None if low is None else round(100 * low, 3),
                years_positive=sum(v > 0 for v in years.values()), years=len(years),
                by_year_pct={str(y): round(100 * v, 3) for y, v in sorted(years.items())})


def _group(rows, key):
    out = {}
    for d, v in rows:
        out.setdefault(key(d), []).append(v)
    return out


def per_order(result, cost):
    return 0.0 if result is None else net(result[0], result[1], cost)


def better(mine_a, theirs_a, mine_b, theirs_b):
    """The protocol's three conditions for ``mine`` over ``theirs``; returns (bool, details)."""
    diff = value_difference(mine_b, theirs_b)
    mean = lambda rows: fmean(v for _, v in rows) if rows else None
    ok = (bool(mine_a and theirs_a and mine_b and theirs_b) and mean(mine_a) > mean(theirs_a)
          and mean(mine_b) > mean(theirs_b) and diff.get("month_low_pct") is not None
          and diff["month_low_pct"] > 0 and diff["years_positive"] >= 3)
    return ok, diff


def score_v6(trades, v2_reference=None):
    result, verdicts = {}, {}
    split = lambda rows: ([r for r in rows if PERIOD_A[0] <= r[0] <= PERIOD_A[1]],
                         [r for r in rows if PERIOD_B[0] <= r[0] <= PERIOD_B[1]])
    for cost in (0.0005, 0.0):
        tag = str(cost)
        # 1. limit rule, per order (an unfilled order is 0)
        part = {}
        for kind in ("P1", "day"):
            rows = [r for r in trades["limit"] if r[1] == kind]
            page = [(r[0], per_order(r[2], cost)) for r in rows]
            fixed = [(r[0], per_order(r[3], cost)) for r in rows]
            (pa, pb), (fa, fb) = split(page), split(fixed)
            page_ok, diff = better(pa, fa, pb, fb)
            fixed_ok, _ = better(fa, pa, fb, pb)
            filled = lambda which: [r for r in rows if r[which] is not None]
            part[kind] = dict(page_A=value_stats(pa), page_B=value_stats(pb), fixed_A=value_stats(fa),
                              fixed_B=value_stats(fb), page_minus_fixed_B=diff,
                              fill_pct=dict(page=round(100 * len(filled(2)) / len(rows), 1),
                                            fixed=round(100 * len(filled(3)) / len(rows), 1)),
                              per_fill_B=dict(page=value_stats([(r[0], net(*r[2][:2], cost)) for r in split(filled(2))[1]]),
                                              fixed=value_stats([(r[0], net(*r[3][:2], cost)) for r in split(filled(3))[1]])),
                              depths={str(d): sum(r[4] == d for r in rows) for d in V6_DEPTHS})
            if cost == 0.0005:
                verdicts[f"limit_{kind}"] = ("ページの規則の方が良い" if page_ok else "いつも −1% の方が良い" if fixed_ok
                                             else "差を確認できない（ページは今の規則のまま、効果は未確認）")
        # 2. ordering, per trade of the four picked
        order = {}
        for kind, idx in (("P1", 2), ("day", 3)):
            picks = {}
            for name, key in (("page", lambda p: p[1]), ("hash", None), ("least", lambda p: -p[1])):
                rows = []
                for d, pool in trades["order"].items():
                    chosen = pool[:] if key is None else sorted(pool, key=key)
                    rows += [(d, net(*p[idx][:2], cost)) for p in chosen[:V6_PICK] if p[idx] is not None]
                picks[name] = split(rows)
            page_ok, diff = better(picks["page"][0], picks["hash"][0], picks["page"][1], picks["hash"][1])
            order[kind] = {f"{n}_{p}": value_stats(v[i]) for n, v in picks.items() for i, p in enumerate("AB")}
            order[kind]["page_minus_hash_B"] = diff
            if cost == 0.0005 and kind == "P1":
                verdicts["order_P1"] = ("ページの順の方が良い" if page_ok
                                        else "差を確認できない（並び順は効果を確かめていない目安）")
        # 3. BOJ decision days
        boj = {}
        for name in ("P1_open", "day_open"):
            rows = [r for r in trades["boj"][name] if not r[4]]
            values = [(r[0], net(r[1], r[2], cost), r[5], r[6]) for r in rows]
            entry = {}
            for form, i in (("buy_day", 2), ("while_held", 3)):
                flagged = [(v[0], v[1]) for v in values if v[i]]
                other = [(v[0], v[1]) for v in values if not v[i]]
                (fa, fb), (oa, ob) = split(flagged), split(other)
                skip_ok, diff = better(oa, fa, ob, fb)
                entry[form] = dict(flagged_A=value_stats(fa), flagged_B=value_stats(fb), other_A=value_stats(oa),
                                   other_B=value_stats(ob), other_minus_flagged_B=diff)
                if cost == 0.0005 and form == "buy_day":
                    skip = (fb and fmean(v for _, v in fb) < 0
                            and fmean(v for _, v in fa) < fmean(v for _, v in oa)
                            and fmean(v for _, v in fb) < fmean(v for _, v in ob)
                            and diff.get("month_low_pct") is not None and diff["month_low_pct"] > 0)
                    verdicts[f"boj_{name}"] = ("発表日は見送ると良くなる" if skip
                                               else "差を確認できない（見送りは勧めない）")
            boj[name] = entry
        result[tag] = dict(limit=part, order=order, boj=boj)
    if v2_reference is not None:
        b = [r for r in trades["boj"]["P1_open"] if PERIOD_B[0] <= r[0] <= PERIOD_B[1] and not r[4]]
        s = summarize([r[:3] for r in b], 0.0005)
        ref = v2_reference["top20"]["kept_B"]["0.0005"]
        verdicts["v2_match"] = (s["n"], s["mean_pct"]) == (ref["n"], ref["mean_pct"])
    return verdicts, result


def run_v6(root, out, supply_root="data/supply"):
    trades = replay_v6(root, supply_root, boj_dates())
    v2 = Path("docs/analysis/mini-swing/results-v2.json")
    reference = json.loads(v2.read_text(encoding="utf-8"))["short_exclusion"]["P1_open"] if v2.exists() else None
    verdicts, table = score_v6(trades, reference)
    sha = Path("docs/analysis/mini-swing/protocol-v6-sha256.txt")
    result = dict(version=V6, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  period_a=[str(d) for d in PERIOD_A], period_b=[str(d) for d in PERIOD_B], per_day=PER_DAY,
                  depths=list(V6_DEPTHS), fill_min=V6_FILL_MIN, pick=V6_PICK, verdicts=verdicts, results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v6.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result


# The forward check of "the smallest gap first" (mini-swing-f1, docs/analysis/mini-swing/protocol-f1.md).
F1 = "mini-swing-f1"
F1_FIRST = date(2026, 12, 18)
F1_LAST = date(2027, 11, 30)
F1_MONTHS_MIN = 7
F1_ORDERS = (("least", lambda p: -p[1]), ("hash", None), ("page", lambda p: p[1]))


def f1_picks(order, days, cost):
    """``{form: [(buy day, net), ...]}``: the first four of each day's pool in each form's order (v6's part 2, P1)."""
    picks = {}
    for name, key in F1_ORDERS:
        rows = []
        for day in sorted(order):
            if day not in days:
                continue
            pool = order[day]
            chosen = pool[:] if key is None else sorted(pool, key=key)
            rows += [(day, net(*p[2][:2], cost)) for p in chosen[:V6_PICK] if p[2] is not None]
        picks[name] = rows
    return picks


def f1_stats(rows):
    if not rows:
        return dict(n=0)
    values = [v for _, v in rows]
    return dict(n=len(values), mean_pct=round(100 * fmean(values), 3),
                win_pct=round(100 * sum(v > 0 for v in values) / len(values), 1), worst_pct=round(100 * min(values), 2))


def f1_difference(mine, theirs):
    """Monthly ``mean(mine) − mean(theirs)`` over months with both: mean, bootstrap low, months above zero."""
    m = {k: fmean(v) for k, v in _group(mine, lambda d: d.strftime("%Y-%m")).items()}
    t = {k: fmean(v) for k, v in _group(theirs, lambda d: d.strftime("%Y-%m")).items()}
    diffs = {k: m[k] - t[k] for k in sorted(m) if k in t}
    if not diffs:
        return dict(months=0)
    low = bootstrap_low(diffs)
    return dict(months=len(diffs), mean_pct=round(100 * fmean(diffs.values()), 3),
                month_low_pct=None if low is None else round(100 * low, 3),
                months_positive=sum(v > 0 for v in diffs.values()),
                by_month_pct={k: round(100 * v, 3) for k, v in diffs.items()})


def f1_verdict(picks):
    """The protocol's verdict at cost 0 from complete picks."""
    mean = lambda rows: fmean(v for _, v in rows) if rows else None
    least, other = picks["least"], picks["hash"]
    if not (least and other):
        return "差を確認できない"
    up, down = f1_difference(least, other), f1_difference(other, least)
    holds = lambda a, b, d: (mean(a) > mean(b) and d.get("month_low_pct") is not None and d["month_low_pct"] > 0
                             and d["months_positive"] >= F1_MONTHS_MIN)
    if holds(least, other, up):
        return "離れ方が小さい順の方が良い"
    if holds(other, least, down):
        return "順番なしの方が良い"
    return "差を確認できない"


def score_f1(order, sessions, supply_ready):
    """Scorecard of the forward check. ``order`` is ``replay_v6(...)["order"]`` for the forward buy days,
    ``sessions`` every cached session, ``supply_ready(day)`` whether that session's short reports were fetched."""
    period = [d for d in sessions if F1_FIRST <= d <= F1_LAST]
    before = {d: sessions[i - 2] for i, d in enumerate(sessions) if i >= 2}
    waiting = [d for d in sorted(order) if not supply_ready(before[d])]
    days = {d for d in order if d not in waiting}
    complete = bool(period) and sessions[-1] >= F1_LAST and all(d in order for d in period)
    out = {}
    for cost in (0.0, 0.0005):
        picks = f1_picks(order, days, cost)
        out[str(cost)] = dict({name: f1_stats(rows) for name, rows in picks.items()},
                              least_minus_hash=f1_difference(picks["least"], picks["hash"]),
                              least_minus_page=f1_difference(picks["least"], picks["page"]))
    verdict = f1_verdict(f1_picks(order, days, 0.0)) if complete else None
    scored = sorted(days)
    return dict(buy_days=len(scored), first_buy_day=str(scored[0]) if scored else None,
                last_buy_day=str(scored[-1]) if scored else None,
                waiting_for_short_reports=[str(d) for d in waiting], complete=complete,
                verdict=verdict or "途中経過（判定は 2027-11-30 までの買いがすべて売り終わった後の最初の採点で1回だけ）",
                results=out)


def run_f1(root, out, supply_root="data/supply"):
    from . import supply_data

    sessions = [date.fromisoformat(d) for d in json.loads((Path(root) / "sessions.json").read_text())]
    trades = replay_v6(root, supply_root, set(), first=F1_FIRST, last=F1_LAST)
    ready = lambda day: supply_data.path_for(supply_root, "short_positions", day).exists()
    card = score_f1(trades["order"], sessions, ready)
    sha = Path("docs/analysis/mini-swing/protocol-f1-sha256.txt")
    result = dict(version=F1, protocol_sha256=sha.read_text().strip() if sha.exists() else None,
                  data_through=str(sessions[-1]), period=[str(F1_FIRST), str(F1_LAST)], per_day=PER_DAY,
                  pick=V6_PICK, **card)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "scorecard.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                              encoding="utf-8")
    return result


V7 = "mini-swing-v7"
V7_BARS = 120
V7_FILL_MIN = 0.45  # the page's rule since 2026-12-17
V7_POINT = 0.05 / 3  # three tests at once
V7_RANGE = (0.005, 0.03)  # the page's buy candidates
V7_ORDERS = (("rsi_low", lambda p: p["rsi"]), ("macd_high", lambda p: -p["hist"]), ("hash", None),
             ("rsi_high", lambda p: -p["rsi"]), ("macd_low", lambda p: p["hist"]),
             ("macd_rising", lambda p: -p["hist_change"]), ("least_gap", lambda p: -p["gap"]))


def ema(values, n):
    """EMA from the simple mean of the first ``n`` values: one output per value from the ``n``-th on."""
    out = [fmean(values[:n])]
    for v in values[n:]:
        out.append(out[-1] + (v - out[-1]) * 2 / (n + 1))
    return out


def macd_histogram(closes):
    """MACD(12, 26) minus its 9-day signal line, one value per close from the 34th on."""
    slow = ema(closes, 26)
    line = [a - b for a, b in zip(ema(closes, 12)[-len(slow):], slow)]
    signal = ema(line, 9)
    return [a - b for a, b in zip(line[-len(signal):], signal)]


def atr_share(history, days=14):
    """Mean true range of the last ``days`` bars over the last close."""
    pairs = list(zip(history[-days - 1:-1], history[-days:]))
    return fmean(max(b[H] - b[L], abs(b[H] - a[C]), abs(b[L] - a[C])) for a, b in pairs) / history[-1][C]


def indicators(history):
    from .swing import rsi

    closes = [b[C] for b in history]
    hist = macd_histogram(closes)
    return dict(rsi=rsi(closes, 14)[-1], hist=hist[-1] / closes[-1], hist_change=(hist[-1] - hist[-2]) / closes[-1],
                atr=atr_share(history), range=fmean((b[H] - b[L]) / b[C] for b in history[-20:]))


def replay_v7(root, supply_root, first=PERIOD_A[0], last=PERIOD_B[1]):
    """``(rows, check)``: per buy day the below-average stocks in hash order. ``rows`` have every indicator, the
    decision bar and the path (the ATR limit needs ``k``, fixed afterwards from period A's depths); ``check`` is
    v6's pool, before the ``V7_BARS`` condition."""
    from collections import deque

    from . import supply_data
    from .supply_backtest import ShortReports
    from .swing_data import load

    _, bars, masters, _ = load(root)
    shorts = ShortReports(strict=True)
    order_days, hold = PLANS["P1"]
    rows_out, check = {}, {}
    back6 = V6_LOOKBACK + 1
    window = deque(maxlen=V7_BARS + hold + 1)
    for day, rows in bars():
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        if len(window) < back6 + hold + 1:
            continue
        frames = list(window)
        past, future = frames[:-hold - 1], frames[-hold - 1:]
        decided, prev = past[-1]
        trade_day = future[0][0]
        if not (first <= trade_day <= last):
            continue
        common = masters.get(f"{decided:%Y-%m}", {})
        eligible = [c for c, b in prev.items() if c in common and b[C] and b[5] and b[6]
                    and b[5] >= MIN_TURNOVER and b[6] <= MAX_PRICE]
        s3_top, _ = short_flags(eligible, shorts.totals(decided))
        clean = lambda b: None if b is None or None in b[:4] else b
        pool6, pool = [], []
        for code in sample(eligible, decided):
            if code in s3_top:
                continue
            history = [clean(r.get(code)) for _, r in past]
            closes = [b[C] for b in history[-V6_SMA:] if b is not None]
            if len(closes) < V6_SMA:
                continue
            gap = prev[code][C] / fmean(closes) - 1
            if gap >= 0:
                continue
            path = [clean(r.get(code)) for _, r in future]
            p1 = simulate_order(path, None, order_days, hold)
            pool6.append(dict(gap=gap, P1=p1))
            if len(history) < V7_BARS or None in history:
                continue
            pool.append(dict(code=code, gap=gap, P1=p1, day=simulate_order(path, None, 0, 0), bar=prev[code],
                             path=path, depth=page_depth(history, V7_FILL_MIN), **indicators(history)))
        check[trade_day] = pool6
        if len(past) == V7_BARS:
            rows_out[trade_day] = pool
    return rows_out, check


def v7_split(rows):
    return tuple([r for r in rows if lo <= r[0] <= hi] for lo, hi in (PERIOD_A, PERIOD_B))


def v7_picks(order, key, kind, cost):
    rows = []
    for d, pool in order.items():
        chosen = pool if key is None else sorted(pool, key=key)
        rows += [(d, net(*p[kind][:2], cost)) for p in chosen[:V6_PICK] if p[kind] is not None]
    return rows


def atr_multiple(order):
    """``k`` giving the ATR rule the page rule's mean depth over period A's orders, to the nearest 0.05."""
    rows = [p for d, pool in order.items() if d <= PERIOD_A[1] for p in pool]
    return round(round(fmean(p["depth"] for p in rows) / fmean(p["atr"] for p in rows) / 0.05) * 0.05, 2)


def v7_limits(order, k, kind):
    """``{rule: [(day, result or None, depth), ...]}`` of one order per stock and day."""
    args = PLANS["P1"] if kind == "P1" else (0, 0)
    depths = dict(atr=lambda p: k * p["atr"], page=lambda p: p["depth"], fixed=lambda p: V6_FIXED)
    return {name: [(d, simulate_order(p["path"], limit_price(p["bar"], depth(p)), *args), depth(p))
                   for d, pool in order.items() for p in pool] for name, depth in depths.items()}


def v7_compare(mine, theirs):
    """The protocol's verdict for ``mine`` over ``theirs`` (``(day, value)`` rows) and the difference in B."""
    (ma, mb), (ta, tb) = v7_split(mine), v7_split(theirs)
    if not (ma and mb and ta and tb):
        return "差を確認できない", dict(months=0)
    mean = lambda rows: fmean(v for _, v in rows)
    monthly = lambda rows: {m: fmean(v) for m, v in _group(rows, lambda d: d.strftime("%Y-%m")).items()}
    m, t = monthly(mb), monthly(tb)
    diffs = {x: m[x] - t[x] for x in sorted(m) if x in t}
    low = bootstrap_low(diffs, point=V7_POINT)
    high = bootstrap_low({x: -v for x, v in diffs.items()}, point=V7_POINT)
    diff = dict(value_difference(mb, tb), a_mean_pct=round(100 * (mean(ma) - mean(ta)), 3),
                month_low_1_67_pct=None if low is None else round(100 * low, 3),
                month_high_1_67_pct=None if high is None else round(-100 * high, 3))
    up = diff["years_positive"]
    down = sum(v < 0 for v in diff["by_year_pct"].values())
    if mean(ma) > mean(ta) and mean(mb) > mean(tb) and low is not None and low > 0 and up >= 3:
        return "良い", diff
    if mean(ma) < mean(ta) and mean(mb) < mean(tb) and high is not None and high > 0 and down >= 3:
        return "悪い", diff
    return "差を確認できない", diff


def v7_stats(rows):
    out = value_stats(rows)
    if rows:
        values = [v for _, v in rows]
        out.update(win_pct=round(100 * sum(v > 0 for v in values) / len(values), 1),
                   worst_pct=round(100 * min(values), 2))
    return out


def score_v7(order, k):
    result, verdicts = {}, {}
    inside = {d: [p for p in pool if V7_RANGE[0] <= p["range"] < V7_RANGE[1]] for d, pool in order.items()}
    for scope, pools in (("all", order), ("page_range", inside)):
        for kind in ("P1", "day"):
            limits = v7_limits(pools, k, kind)
            for cost in (0.0, 0.0005):
                picks = {name: v7_picks(pools, key, kind, cost) for name, key in V7_ORDERS}
                orders = {name: [(d, per_order(r, cost)) for d, r, _ in rows] for name, rows in limits.items()}
                part = {name: {p: v7_stats(v) for p, v in zip("AB", v7_split(rows))}
                        for name, rows in picks.items()}
                part["limit"] = {}
                for name, rows in limits.items():
                    entry = {}
                    for p, v, raw in zip("AB", v7_split(orders[name]), v7_split(rows)):
                        done = [(r[0], net(*r[1][:2], cost)) for r in raw if r[1] is not None]
                        entry[p] = dict(v7_stats(v), fill_pct=round(100 * len(done) / len(raw), 1) if raw else None,
                                        depth_pct=round(100 * fmean(r[2] for r in raw), 2) if raw else None,
                                        per_fill=v7_stats(done))
                    part["limit"][name] = entry
                part["versus"] = {}
                for name, mine, theirs in (("rsi_low", picks["rsi_low"], picks["hash"]),
                                           ("macd_high", picks["macd_high"], picks["hash"]),
                                           ("atr_limit", orders["atr"], orders["page"]),
                                           ("ref_rsi_high", picks["rsi_high"], picks["hash"]),
                                           ("ref_macd_low", picks["macd_low"], picks["hash"]),
                                           ("ref_macd_rising", picks["macd_rising"], picks["hash"]),
                                           ("ref_least_gap", picks["least_gap"], picks["hash"]),
                                           ("ref_macd_high_minus_least_gap", picks["macd_high"], picks["least_gap"]),
                                           ("ref_atr_minus_fixed", orders["atr"], orders["fixed"])):
                    verdict, diff = v7_compare(mine, theirs)
                    part["versus"][name] = dict(diff, meets=verdict)
                    if scope == "all" and kind == "P1" and cost == 0.0 and not name.startswith("ref_"):
                        verdicts[name] = verdict
                result[f"{scope}/{kind}/{cost:g}"] = part
    return verdicts, result


def check_v6(check, reference):
    """Hash and least-gap picks of v6's pool in B at 0.05% equal results-v6.json."""
    for name, key in (("hash", None), ("least", lambda p: -p["gap"])):
        stats = value_stats(v7_split(v7_picks(check, key, "P1", 0.0005))[1])
        if (stats["n"], stats["mean_pct"]) != (reference[f"{name}_B"]["n"], reference[f"{name}_B"]["mean_pct"]):
            return False
    return True


def run_v7(root, out, supply_root="data/supply"):
    docs = Path("docs/analysis/mini-swing")
    order, check = replay_v7(root, supply_root)
    reference = json.loads((docs / "results-v6.json").read_text(encoding="utf-8"))["results"]["0.0005"]["order"]["P1"]
    if not check_v6(check, reference):
        raise ValueError("照合：v6 の並び順の件数・平均と一致しません。結果は書きません")
    k = atr_multiple(order)
    verdicts, table = score_v7(order, k)
    days = [d for d in order if order[d]]
    result = dict(version=V7, protocol_sha256=(docs / "protocol-v7-sha256.txt").read_text().strip(),
                  first_buy_day=str(min(days)), last_buy_day=str(max(days)), period_b_from=str(PERIOD_B[0]),
                  v6_match=True, atr_multiple=k, pool_per_day=round(fmean(len(p) for p in order.values()), 1),
                  verdicts=verdicts, results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v7.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result
