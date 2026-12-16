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


def bootstrap_low(months, rounds=2000, seed=1):
    """Lower 5% point of the mean of monthly means, resampling months."""
    values = list(months.values())
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(fmean(rng.choices(values, k=len(values))) for _ in range(rounds))
    return means[int(0.05 * rounds)]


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
