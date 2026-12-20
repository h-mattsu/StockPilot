"""What happened after the page's limit buys filled, on one-minute bars (mini-swing-v9,
docs/analysis/mini-swing/protocol-v9.md).

``orders`` repeats the watchlist's own choice and limits for every past session, ``trade`` plays one order through the
day's minutes, ``score`` applies the protocol's fixed rules.
"""

from collections import Counter, defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
import json
from pathlib import Path
import random
from statistics import fmean

from . import minute_data
from . import score_swing as sw
from . import watch_fill, watch_page as page

VERSION = "mini-swing-v9"
FIRST_BUY, LAST_BUY, SECOND_HALF = date(2024, 12, 20), date(2026, 11, 30), date(2026, 1, 1)
LISTED, ORDERS, FILLS_A_DAY = 20, 10, 5
TARGETS, STOPS = (0.5, 1.0, 1.5, 2.0), (-2.0, -3.0)
PLAN = (1.0, -3.0)
RIVALS = {"損切り−2%": (1.0, -2.0), "利益確定+0.5%": (0.5, -3.0), "利益確定+1.5%": (1.5, -3.0),
          "利益確定なし": (None, -3.0)}
ROUNDS, POINT = 10_000, 0.05 / 5
TOLERANCE = 5e-4
SLIP = 0.001
AFTERNOON = "12:30"


def limit_of(history):
    """The page's suggested limit in that day's yen and its past fill share, capped at the 20-day average."""
    close, rates = history[-1][5], page.fill_rates(history, page.LADDER)
    depth = max((d for d in page.LADDER if rates.get(d, 0) >= page.FILL_MIN), default=page.LADDER[0])
    price, rate = page.tick_floor(close * (1 - depth)), rates.get(depth)
    sma = sum(b[4] for b in history[-20:]) / 20 * close / history[-1][4]
    if price > sma:
        price = page.tick_floor(sma)
        rate = page.fill_rates(history, (1 - sma / close,)).popitem()[1]
    return price, rate


def daily_orders(chosen, bars, results_soon):
    """The day's orders from ``watch_fill.choose``'s rows: the list of 20, then its first 10 that get a limit."""
    listed, sectors = [], Counter()
    for row in chosen:
        if len(listed) == LISTED:
            break
        if (row.get("sector") and sectors[row["sector"]] >= watch_fill.MAX_PER_SECTOR) or results_soon(row["code"]):
            continue
        sectors[row["sector"]] += 1
        listed.append(row)
    out = []
    for row in listed:
        price, rate = limit_of(bars[row["code"]])
        if row["tier"] < 2 and rate is not None and round(100 * rate) >= 100 * page.CANDIDATE_MIN:
            out.append((row["code"], price))
    return out[:ORDERS]


class Results:
    """The evening estimate of each stock's next results (``watch_page.earnings_from_cache``), read once."""

    def __init__(self, supply_root, sessions):
        from . import supply_data

        self.rows = defaultdict(list)
        for d in sessions:
            for r in supply_data.read(supply_root, "fins_summary", d) or []:
                if "FinancialStatements" in (r.get("DocType") or ""):
                    self.rows[r["Code"]].append((d, r))

    def soon(self, code, day):
        from .jquants import JQuantsMarketData
        from .valuation import next_earnings
        from .watchlist import weekdays_between

        reports = []
        for d, r in self.rows[code]:
            if day - timedelta(days=400) < d <= day:
                try:
                    reports.append(JQuantsMarketData.parse_summary(r))
                except Exception:  # noqa: BLE001 - as the evening run
                    continue
        estimate = next_earnings(reports, day).get("estimated_date") if reports else None
        return estimate is not None and 0 <= weekdays_between(day, estimate) <= 2


def orders(root, supply_root, store, first=FIRST_BUY, last=LAST_BUY, log=print, chosen_on=None, notes=None):
    """``{buy day: [(code, limit, the day's daily bar as traded)]}`` and the number of orders left out for a split.

    ``notes`` (a dict) is given ``notes[buy day, code] = (adjusted history, limit)`` of every order.
    With ``chosen_on`` only the choice of that evening is returned (the check against the live list)."""
    from . import mini_swing as ms, supply_data
    from .candidates import Snapshots, gather, screen_candidates, v2_rules
    from .plan_test import MARKETS, CachedSource
    from .supply_backtest import ShortReports
    from .swing_data import load

    every = [date.fromisoformat(d) for d in json.loads((Path(root) / "sessions.json").read_text())]
    if chosen_on:
        first, last = chosen_on, chosen_on
    sessions, bars, _, _ = load(root, first - timedelta(days=330), last)
    results = Results(supply_root, [d for d in every if first - timedelta(days=440) < d <= last])
    shorts, window, days = ShortReports(strict=True), deque(maxlen=sw.PAST), sw._Days()
    cache = Snapshots(CachedSource(days, None, Path(supply_root) / "fins_summary", store))
    rules = v2_rules(markets=MARKETS, max_lot_cost_yen=sw.MAX_LOT)

    def choose(n):
        decided, past = sessions[n], list(window)
        days.put(past)
        cache.prices.clear()
        inputs = gather(cache, sessions[n - sw.PAST + 1:n + 1], sw.PAST - 1, rules)[:3]
        forecasts = [f for d in sessions[:n + 1] if (decided - d).days < 200 for f in cache.forecast(d)]
        screen = screen_candidates(decided, *inputs, rules, forecasts)
        if screen["status"] != "completed":
            raise ValueError(f"{decided}: スクリーニングを計算できません（{screen.get('reason')}）")
        left = ms.short_flags(list(screen["scored"]), shorts.totals(decided))[0]
        pool = [dict(code=c, sector=r.get("sector"), quality=r["ranks"]["quality"], revision=r["ranks"]["revision"])
                for c, r in screen["scored"].items() if c not in left]
        history = {r["code"]: [(d, b[0], b[1], b[2], b[3], b[6]) for d, rows in past
                               if (b := rows.get(r["code"])) and None not in b[:4]][-(page.LOOKBACK + 25):] for r in pool}
        return watch_fill.choose(pool, history, decided), history

    out, split, waiting = {}, 0, None
    for n, (day, rows) in enumerate(bars()):
        if waiting:
            made = []
            for code, limit, scale in waiting:
                b = rows.get(code)
                if not b or None in b[:4] or not b[6]:
                    made.append((code, limit, None))
                elif abs(b[6] / b[3] / scale - 1) > 0.01:
                    split += 1
                else:
                    made.append((code, limit, tuple(v * b[6] / b[3] for v in b[:4])))
            out[day] = made
            if len(out) % 50 == 0:
                log(f"{day} まで（{len(out)}日）")
        window.append((day, rows))
        shorts.add(supply_data.read(supply_root, "short_positions", day))
        waiting = None
        if chosen_on:
            if day == chosen_on:
                return choose(n)[0]
        elif n + 1 < len(sessions) and first <= sessions[n + 1] <= last:
            chosen, history = choose(n)
            waiting = [(code, limit, history[code][-1][5] / history[code][-1][4]) for code, limit in
                       daily_orders(chosen, history, lambda code: results.soon(code, day))]
            if notes is not None:
                notes.update({(sessions[n + 1], code): (history[code], limit) for code, limit, _ in waiting})
    return out, split


def matches(bars, daily):
    """The minutes' open, high, low and close agree with the daily bar."""
    mine = (bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4])
    return all(abs(a / b - 1) <= TOLERANCE for a, b in zip(mine, daily))


def fill(bars, limit):
    """``(index of the minute, price, at an opening)`` where the buy limit filled, or None."""
    for n, (time, o, _, low, _, _) in enumerate(bars):
        opening = n == 0 or (time >= AFTERNOON > bars[n - 1][0])
        if opening and o < limit:
            return n, o, True
        if low < limit:
            return n, limit, False
    return None


def trade(bars, filled, target_pct, stop_pct, kind=False, slip=0.0):
    """``(return, why)`` of one fill; ``kind`` is the lenient reading of what happened within one minute."""
    at, buy, _ = filled
    target, stop = page.plan_prices(buy, dict(target_pct=target_pct, stop_pct=stop_pct or -100.0))
    if stop_pct is None:
        stop = None
    for n in range(at, len(bars)):
        _, o, high, low, _, _ = bars[n]
        up = target is not None and high > target and (n > at or kind)
        down = stop is not None and low <= stop
        if up and (kind or not down):
            return target / buy - 1, "target"
        if down:
            return (stop if n == at else min(o, stop)) * (1 - slip) / buy - 1, "stop"
    return bars[-1][4] / buy - 1, "close"


def after_drop(bars, filled, drop=-2.0):
    """After falling ``drop``%: which came first, +1%, -3%, or neither with the close above or below the purchase."""
    at, buy, _ = filled
    target, level = page.plan_prices(buy, dict(target_pct=1.0, stop_pct=drop))
    stop = page.plan_prices(buy, dict(target_pct=1.0, stop_pct=-3.0))[1]
    start = next((n for n in range(at, len(bars)) if bars[n][3] <= level), None)
    if start is None or any(b[2] > target for b in bars[at + 1:start]):
        return None
    for n in range(start, len(bars)):
        if bars[n][3] <= stop:
            return "−3%まで下げた"
        if n > start and bars[n][2] > target:
            return "+1%に届いた"
    return "引けで買値以上" if bars[-1][4] >= buy else "引けで買値より下"


def plans():
    return [(t, s) for t in (*TARGETS, None) for s in (*STOPS, None)]


def replay(book, minute_root, workers=8):
    """One row per fill, in the order of the fills within each day, and the counts of what was left out."""
    wanted = defaultdict(set)
    saved = {p.name[:-7].rsplit("_", 1)[1]: p for p in Path(minute_root).glob("*.csv.gz")}
    for day, made in book.items():
        path = saved.get(f"{day:%Y%m}") or saved.get(f"{day:%Y%m%d}")
        if path is None:
            raise ValueError(f"{day} の分足がありません")
        wanted[path] |= {(str(day), code) for code, _, daily in made if daily}
    minutes = {}
    with ProcessPoolExecutor(workers) as pool:
        for part in pool.map(minute_data.rows, wanted, wanted.values()):
            minutes.update(part)
    count, rows = Counter(days=len(book)), []
    for day, made in sorted(book.items()):
        for code, limit, daily in made:
            count["orders"] += 1
            if daily is None:
                count["no_trade"] += 1
                continue
            bars = minutes.get((str(day), code))
            if not bars or not matches(bars, daily):
                count["mismatch"] += 1
                continue
            count["checked"] += 1
            filled = fill(bars, limit)
            if filled:
                rows.append(dict(day=day, code=code, time=bars[filled[0]][0], opening=filled[2], buy=filled[1],
                                 bars=bars, filled=filled, daily=daily, limit=limit))
    count["fills"] = len(rows)
    rows.sort(key=lambda r: (r["day"], r["time"]))
    return rows, dict(count)


def resampled(values, points, rounds=ROUNDS, seed=1):
    """Points of the mean over fills when whole months are drawn again; ``values`` are ``(day, value)``."""
    months = defaultdict(list)
    for day, v in values:
        months[day.strftime("%Y-%m")].append(v)
    sums, rng, means = [(sum(v), len(v)) for v in months.values()], random.Random(seed), []
    for _ in range(rounds):
        drawn = rng.choices(sums, k=len(sums))
        means.append(sum(s for s, _ in drawn) / sum(n for _, n in drawn))
    means.sort()
    return [means[min(int(p * rounds), rounds - 1)] for p in points]


def judged(values):
    """+1, -1 or 0 by the protocol's rule, and the figures."""
    first = [v for d, v in values if d < SECOND_HALF]
    second = [v for d, v in values if d >= SECOND_HALF]
    low, high = resampled(values, (POINT, 1 - POINT))
    a, b = fmean(first), fmean(second)
    sign = 1 if min(a, b, low) > 0 else -1 if max(a, b, high) < 0 else 0
    pct = lambda v: round(100 * v, 3)
    return sign, dict(mean_pct=pct(fmean(v for _, v in values)), first_half_pct=pct(a), second_half_pct=pct(b),
                      low_1_pct=pct(low), high_1_pct=pct(high))


def share(values):
    low, high = resampled(values, (0.025, 0.975))
    return dict(pct=round(100 * fmean(v for _, v in values), 1), low=round(100 * low, 1), high=round(100 * high, 1))


def describe(rows, plan, kind=False, slip=0.0):
    done = [trade(r["bars"], r["filled"], *plan, kind=kind, slip=slip) for r in rows]
    if not done:
        return dict(fills=0)
    values, n = sorted(v for v, _ in done), len(done)
    of = lambda why: round(100 * sum(w == why for _, w in done) / n, 1)
    return dict(fills=n, mean_pct=round(100 * fmean(values), 3), win_pct=round(100 * sum(v > 0 for v in values) / n, 1),
                target_pct=of("target"), stop_pct=of("stop"), close_pct=of("close"),
                p05_pct=round(100 * values[n // 20], 2), worst_pct=round(100 * values[0], 2))


def daily_range_of(rows, target_pct):
    """The page's cautious and largest share for the same fills, counted on the daily bars."""
    low = high = 0
    for r in rows:
        target, stop = page.plan_prices(r["buy"], dict(target_pct=target_pct, stop_pct=-3.0))
        if r["daily"][2] > stop:
            low += r["daily"][3] > target
            high += r["daily"][1] > target
    return round(100 * low / len(rows), 1), round(100 * high / len(rows), 1)


def score(rows):
    name = lambda plan: f"{'なし' if plan[0] is None else plan[0]}/{'なし' if plan[1] is None else plan[1]}"
    readings = {"strict": False, "lenient": True}
    results = {k: {name(p): describe(rows, p, kind) for p in plans()} for k, kind in readings.items()}
    reach = {}
    for k, kind in readings.items():
        hit = lambda t, s, why: share([(r["day"], trade(r["bars"], r["filled"], t, s, kind)[1] == why) for r in rows])
        reach[k] = dict({name((t, s)): hit(t, s, "target") for t in TARGETS for s in (*STOPS, None)},
                        **{f"下げる{s}": hit(None, s, "stop") for s in STOPS})
    verdicts = {}
    words = dict(plan={1: "プラス", -1: "マイナス", 0: "確認できない"}, rival={1: "良い", -1: "悪い", 0: "差を確認できない"})
    for label, plan in {"今の売り方": PLAN, **RIVALS}.items():
        signs, figures = [], {}
        for k, kind in readings.items():
            mine = [trade(r["bars"], r["filled"], *plan, kind=kind)[0] for r in rows]
            base = [0.0 if plan == PLAN else trade(r["bars"], r["filled"], *PLAN, kind=kind)[0] for r in rows]
            sign, figures[k] = judged([(r["day"], m - b) for r, m, b in zip(rows, mine, base)])
            signs.append(sign)
        verdicts[label] = dict(verdict=words["plan" if plan == PLAN else "rival"][signs[0] if signs[0] == signs[1] else 0],
                               **figures)
    seen, early = Counter(), []
    for r in rows:
        seen[r["day"]] += 1
        if seen[r["day"]] <= FILLS_A_DAY:
            early.append(r)
    parts = {"寄付き": lambda r: r["opening"] and r["time"] < AFTERNOON, "後場": lambda r: r["time"] >= AFTERNOON}
    parts["前場"] = lambda r: not parts["寄付き"](r) and not parts["後場"](r)
    reference = dict(
        daily_bar_range={str(t): daily_range_of(rows, t) for t in TARGETS},
        by_time={k: describe([r for r in rows if f(r)], PLAN) for k, f in parts.items()},
        first_five=describe(early, PLAN), stop_slip={name(p): describe(rows, p, slip=SLIP) for p in (PLAN, (1.0, -2.0))},
        after_minus_2=dict(Counter(w for r in rows if (w := after_drop(r["bars"], r["filled"])))))
    return dict(verdicts=verdicts, reach=reach, plans=results, reference=reference)


def check_choice(root, supply_root, store, saved):
    """The replay's choice for the saved evening has the live list's stocks in the same order."""
    live = json.loads(Path(saved).read_text(encoding="utf-8"))
    mine = orders(root, supply_root, store, chosen_on=date.fromisoformat(live["as_of"]))
    return [r["code"] for r in mine], [r["code"] for r in live["rows"]]


def run(root, out, supply_root="data/supply", store="data/plan-test", minute_root="data/minute"):
    book, split = orders(root, supply_root, store)
    rows, count = replay(book, minute_root)
    matched = count["checked"] / (count["checked"] + count.get("mismatch", 0))
    if matched < 0.99:
        raise ValueError(f"照合：分足と日足の四本値が {100 * matched:.1f}% しか合いません")
    sha = Path("docs/analysis/mini-swing/protocol-v9-sha256.txt").read_text().split()[0]
    result = dict(version=VERSION, protocol_sha256=sha, first_buy_day=str(min(book)), last_buy_day=str(max(book)),
                  counts=dict(count, split=split, matched_pct=round(100 * matched, 2)), **score(rows))
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v9.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result
