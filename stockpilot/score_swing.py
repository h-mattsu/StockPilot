"""Whether the candidate screen's score, its value factor or a low past fall rate helps a 1-3 session trade
(mini-swing-v8, docs/analysis/mini-swing/protocol-v8.md).

Every fifth session the eligible stocks of screen v2 are split by each measure; the top fifth is compared with every
stock of the pool, each bought at the next open and sold by the mini swing plan (+3% / -5% / the 3rd close). One
judgment date is one observation. ``replay`` collects the trades, ``score`` applies the protocol's fixed rules.
"""

from collections import deque
from datetime import date
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import fmean

from . import mini_swing as ms

VERSION = "mini-swing-v8"
MAX_LOT = 300_000
PAST, AHEAD, STEP = 121, 20, 5
FIRST = date(2017, 7, 3)
FALL, FALL_DAYS, FALL_WINDOW = 0.05, 3, 60
GROUPS = 5
PLACES = 40  # the top 20 and its reserve
KINDS = ("P1", "day", "limit", "hold20")
MEASURES = {"score": lambda r: -r["score"], "value": lambda r: -r["value"],
            "safe": lambda r: (r["fall_rate"], r["range"]), "quality": lambda r: -r["quality"],
            "revision": lambda r: -r["revision"], "momentum": lambda r: -r["momentum"],
            "low_pbr": lambda r: r["pbr"] if r["pbr"] is not None and r["pbr"] > 0 else float("inf")}
MAIN = ("score", "value", "safe")


def clean(bar):
    return None if bar is None or None in bar[:4] else bar


def fall_rate(history):
    """Share of the last ``FALL_WINDOW`` sessions with the next ``FALL_DAYS`` known whose low fell 5% below the close."""
    starts = range(len(history) - FALL_DAYS - FALL_WINDOW, len(history) - FALL_DAYS)
    return fmean(min(b[ms.L] for b in history[s + 1:s + 1 + FALL_DAYS]) <= history[s][ms.C] * (1 - FALL)
                 for s in starts)


class _Days:
    """The window's bars as the screen's price rows (``plan_test.CachedSource`` reads ``index`` and ``days``)."""

    def __init__(self):
        self.index, self.days = {}, {}

    def put(self, frames):
        self.index = {d: d for d, _ in frames}
        self.days = {d: {c: (b[0], b[3], b[6], b[5]) for c, b in rows.items() if b} for d, rows in frames}


def results_of(path, limit):
    order_days, hold = ms.PLANS["P1"]
    last = path[AHEAD - 1] if len(path) >= AHEAD else None
    return dict(P1=ms.simulate_order(path, None, order_days, hold), day=ms.simulate_order(path, None, 0, 0),
                limit=None if limit is None else ms.simulate_order(path, limit, order_days, hold),
                hold20=None if path[0] is None or last is None else (path[0][ms.O], last[ms.C], "close"))


def replay(root, supply_root, store, api=None, reference=None, log=print):
    """``(dates, skipped, checked)``: ``dates`` maps each buy day to its stocks' measures and trades; ``reference``
    is plan-test-v1's result, whose picks the screen must reproduce."""
    from . import supply_data
    from .candidates import Snapshots, gather, pick, screen_candidates, v2_rules
    from .plan_test import HALTED, MARKETS, CachedSource
    from .supply_backtest import ShortReports
    from .swing_data import load

    sessions, bars, _, _ = load(root)
    begin = next(n for n, d in enumerate(sessions) if d >= FIRST)
    shorts, window, days = ShortReports(strict=True), deque(maxlen=PAST + AHEAD), _Days()
    cache = Snapshots(CachedSource(days, api, Path(supply_root) / "fins_summary", store))
    rules = v2_rules(markets=MARKETS, max_lot_cost_yen=MAX_LOT)
    expected = {r["date"]: {t["code"] for t in r["trades"]} for r in (reference or {}).get("rows", [])}
    dates, skipped, checked = {}, [], 0

    def judge(n, frames):
        nonlocal checked
        past, future = frames[:PAST], frames[PAST:]
        decided, trade_day = past[-1][0], future[0][0]
        days.put(past)
        cache.prices.clear()
        for old in [d for d in cache.forecasts if (decided - d).days > 220]:
            del cache.forecasts[old]
        shift = n - PAST + 1
        inputs = gather(cache, sessions[shift:n + 1], PAST - 1, rules)[:3]
        forecasts = [f for d in sessions[:n + 1] if 0 <= (decided - d).days < 200 for f in cache.forecast(d)]
        screen = screen_candidates(decided, *inputs, rules, forecasts)
        if screen["status"] != "completed":
            if not any(sessions[n - k] == HALTED for k in (0, *rules.lookbacks)):
                raise ValueError(f"{decided}: スクリーニングを計算できません（{screen.get('reason')}）")
            skipped.append(str(decided))
            return
        if str(decided) in expected:
            same = screen_candidates(decided, *inputs, v2_rules(markets=MARKETS), forecasts)
            got = {c["code"] for c in same["candidates"]}
            if not expected[str(decided)] <= got or len(got) > 20:
                raise ValueError(f"照合：{decided} の上位20銘柄が plan-test-v1 と一致しません")
            checked += 1
        scored = screen["scored"]
        left = ms.short_flags(list(scored), shorts.totals(decided))[0]
        ordered = sorted(scored.values(), key=lambda r: r["place"])
        listed = {r["code"] for r in pick(ordered, v2_rules(top=PLACES), left)}
        rows = []
        for code, r in scored.items():
            if code in left:
                continue
            history = [clean(b.get(code)) for _, b in past][-(FALL_WINDOW + FALL_DAYS):]
            if None in history:
                continue
            path = [clean(b.get(code)) for _, b in future]
            depth = ms.page_depth(history, ms.V7_FILL_MIN)
            closes = [b[ms.C] for b in history[-20:]]
            rows.append(dict(
                code=code, score=r["score"], pbr=r["pbr"], listed=code in listed, **r["ranks"],
                fall_rate=fall_rate(history), below=closes[-1] < fmean(closes),
                range=fmean((b[ms.H] - b[ms.L]) / b[ms.C] for b in history[-20:]),
                tie=sha256(f"{decided}{code}".encode()).hexdigest(),
                trades=results_of(path, None if depth is None else ms.limit_price(history[-1], depth))))
        dates[trade_day] = rows
        if len(dates) % 50 == 0:
            log(f"{decided} まで（{len(dates)}判断日）")

    total = len(sessions)
    for m in range(total + AHEAD):
        if m == 0:
            stream = bars()
        day, rows = next(stream) if m < total else (None, {})
        window.append((day, rows))
        n = m - AHEAD  # the decision session: the window holds ``AHEAD`` sessions after it
        if n + 1 < total and n + 1 >= PAST and sessions[n + 1] > ms.PERIOD_B[1]:
            break
        if n >= 0:
            shorts.add(supply_data.read(supply_root, "short_positions", sessions[n]))
        if n >= begin and (n - begin) % STEP == 0 and n + 1 < total:
            judge(n, list(window))
    return dates, skipped, checked


def in_pool(row):
    return row["below"] and ms.V7_RANGE[0] <= row["range"] < ms.V7_RANGE[1]


def split(rows, measure):
    """The day's stocks in ``GROUPS`` equal parts (rounded up), the best by ``measure`` first."""
    ordered = sorted(rows, key=lambda r: (MEASURES[measure](r), r["tie"]))
    size = ceil(len(ordered) / GROUPS)
    return [ordered[i * size:(i + 1) * size] for i in range(GROUPS)]


def value_of(row, kind, cost):
    done = row["trades"][kind]
    if done is None:
        return 0.0 if kind == "limit" else None
    return ms.net(done[0], done[1], cost)


def daily(groups, kind, cost):
    """``[(buy day, mean return)]`` of one group of stocks per date."""
    out = []
    for day, rows in groups.items():
        values = [v for r in rows if (v := value_of(r, kind, cost)) is not None]
        if values:
            out.append((day, fmean(values)))
    return out


def daily_stops(groups):
    out = []
    for day, rows in groups.items():
        done = [r["trades"]["P1"] for r in rows if r["trades"]["P1"] is not None]
        if done:
            out.append((day, -fmean(t[2] == "stop" for t in done)))
    return out


def describe(groups, kind, cost):
    """Per period: the mean over dates, and over single trades the win, stop, target and tail figures."""
    out = {}
    for name, part in zip("AB", ms.v7_split(daily(groups, kind, cost))):
        if not part:
            out[name] = dict(dates=0)
            continue
        days = {d for d, _ in part}
        trades = [t for d, rows in groups.items() if d in days for r in rows if (t := r["trades"][kind]) is not None]
        values = sorted(ms.net(t[0], t[1], cost) for t in trades)
        share = lambda n: round(100 * n / len(trades), 1) if trades else None
        out[name] = dict(dates=len(part), trades=len(trades), mean_pct=round(100 * fmean(v for _, v in part), 3),
                         win_pct=share(sum(v > 0 for v in values)), stop_pct=share(sum(t[2] == "stop" for t in trades)),
                         target_pct=share(sum(t[2] == "target" for t in trades)),
                         p05_pct=round(100 * values[len(values) // 20], 2) if values else None,
                         worst_pct=round(100 * values[0], 2) if values else None)
    return out


def score(dates):
    verdicts, result = {}, {}
    pools = dict(main={d: [r for r in rows if in_pool(r)] for d, rows in dates.items()}, all=dates)
    for scope, pool in pools.items():
        pool = {d: rows for d, rows in pool.items() if len(rows) >= GROUPS}
        parts = {m: {d: split(rows, m) for d, rows in pool.items()} for m in MEASURES}
        groups = {"pool": pool, "listed": {d: [r for r in rows if r["listed"]] for d, rows in pool.items()},
                  **{f"{m}_{i + 1}": {d: p[i] for d, p in by_day.items()}
                     for m, by_day in parts.items() for i in range(GROUPS)}}
        base_stops = daily_stops(pool)
        for kind in KINDS:
            for cost in (0.0, 0.0005):
                base, cell = daily(pool, kind, cost), {}
                for name, group in groups.items():
                    cell[name] = describe(group, kind, cost)
                    if name == "pool" or not (name == "listed" or name.endswith("_1")):
                        continue
                    held = {d for d, _ in daily(group, kind, cost)}
                    verdict, diff = ms.v7_compare(daily(group, kind, cost), [b for b in base if b[0] in held])
                    cell[name]["versus_pool"] = dict(diff, meets=verdict)
                    if kind == "P1" and cost == 0.0:
                        stops = daily_stops(group)
                        less, gap = ms.v7_compare(stops, [b for b in base_stops if b[0] in held])
                        less = {"良い": "少ない", "悪い": "多い"}.get(less, less)
                        cell[name]["fewer_stops"] = dict(gap, meets=less)
                        if scope == "main" and name[:-2] in MAIN:
                            verdicts[name[:-2]] = dict(mean=verdict, stops=less)
                result[f"{scope}/{kind}/{cost:g}"] = cell
    return verdicts, result


def run(root, out, supply_root="data/supply", store="data/plan-test", api=None):
    docs = Path("docs/analysis")
    reference = json.loads((docs / "plan-test" / "results.json").read_text(encoding="utf-8"))
    dates, skipped, checked = replay(root, supply_root, store, api, reference)
    if checked != len(reference["rows"]):
        raise ValueError(f"照合：plan-test-v1 の {len(reference['rows'])} 判断日のうち {checked} 日しか比べていません")
    verdicts, table = score(dates)
    size = [sum(in_pool(r) for r in rows) for rows in dates.values()]
    result = dict(version=VERSION, protocol_sha256=(docs / "mini-swing/protocol-v8-sha256.txt").read_text().strip(),
                  first_buy_day=str(min(dates)), last_buy_day=str(max(dates)), dates=len(dates), skipped=skipped,
                  plan_test_match=checked, pool_per_date=round(fmean(size), 1), smallest_pool=min(size),
                  eligible_per_date=round(fmean(len(r) for r in dates.values()), 1), verdicts=verdicts, results=table)
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "results-v8.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    return result
