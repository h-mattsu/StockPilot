"""Keep the watchlist at its size with the stocks the user's rules choose each evening.

The user asked on 2026-12-17 that the watchlist always hold 20 stocks (``rules.max_entries``), and on 2026-12-19 chose how
the automatic ones are picked, for limit buys sold the same day (+1% / -3% / that day's close). Every evening after the
holdings check ``choose`` takes the screen's eligible stocks (``daily_picks``: TSE Prime, turnover, a 100-share lot within
``max_yen``, a forecast profit, without the top 20% by reported short positions) that move 0.5-3% a day and keeps those in

1. the better half by business: forecast ROE plus the change of the company's own forecast (the screen's ranks), and
2. the half that fell least often: the share of the last 60 sessions from whose close the price lost 5% within 3 sessions.

They are ranked by the second measure, the calmest first: stocks under their 20-day average, then those at most
``NEAR_MAX`` above it, then the rest, at most two a sector. ``fill`` replaces the automatic entries with the first of them
every evening; the entries the user added stay until their own end condition. Stocks held, with results estimated in the
holding days, or just dropped by an end condition are left out.

On 2026-12-25 the user chose to leave out the stocks of a down type (``stock_types``: C expectations run out, D a market
turning down, E a loss with no forecast profit), which touched -3% within 3 sessions in 54-71% of cases (2018-2025, seen
data) against 38% without a type. An automatic entry that becomes one is dropped; the user's own entries stay, and the
page shows the type of every stock (``<day>-selection.json``'s ``types``).

Over 2017-2026 (seen data, not a validation) the ten calmest under the average lost 3% or more on 1-2 of 100 fills against
3-5 for every stock, and the mean sold at the close stayed about 0: the rules avoid large losses, they earn nothing extra.
"""

from datetime import date, timedelta
import json
from math import ceil
from pathlib import Path

from . import stock_types
from . import watchlist as watch
from .daily_picks import DEFAULT_PLAN
from .files import publish
from .earnings_dates import in_plan
from .watch_page import NEAR_MAX, RANGE_MAX, RANGE_MIN, daily_range, earnings_from_cache, recent_bars, tick_floor, yen

SMA_DAYS = 20
CANCEL_BELOW_LOW = 0.95
WATCH_DAYS = 42
BREAKS = ["業績予想の下方修正", "悪い開示（不祥事・大口の売りなど）"]
FALL, FALL_DAYS, FALL_WINDOW = 0.05, 3, 60
MAX_PER_SECTOR = 2


def is_automatic(entry):
    return bool(entry.reasons) and entry.reasons[0].startswith("自動")


def fall_rate(bars):
    """Share of the last ``FALL_WINDOW`` closes with ``FALL_DAYS`` sessions after them whose low then fell 5% below."""
    starts = range(len(bars) - FALL_DAYS - FALL_WINDOW, len(bars) - FALL_DAYS)
    return sum(min(b[3] for b in bars[s + 1:s + 1 + FALL_DAYS]) <= bars[s][4] * (1 - FALL) for s in starts) / FALL_WINDOW


def choose(pool, bars, day):
    """The stocks of ``pool`` (``daily_picks.save``) both rules keep, in the order to watch them."""
    rows = []
    for r in pool:
        history = bars.get(r["code"], [])
        if len(history) < FALL_WINDOW + FALL_DAYS or history[-1][0] != day:
            continue
        moves = daily_range(history)
        if not RANGE_MIN <= moves < RANGE_MAX:
            continue
        average = sum(b[4] for b in history[-SMA_DAYS:]) / SMA_DAYS
        rows.append(dict(r, range_pct=100 * moves, fall_pct=100 * fall_rate(history), business=r["quality"] + r["revision"],
                         above_pct=100 * (1 - average / history[-1][4])))  # as the page: in % of the close
    half = ceil(len(rows) / 2)
    good = {r["code"] for r in sorted(rows, key=lambda r: (-r["business"], r["code"]))[:half]}
    calm = lambda r: (r["fall_pct"], r["range_pct"], r["code"])
    kept = [r for r in sorted(rows, key=calm)[:half] if r["code"] in good]
    tier = lambda r: 0 if r["above_pct"] < 0 else 1 if r["above_pct"] <= 100 * NEAR_MAX else 2
    return [dict(r, rank=n, tier=tier(r)) for n, r in enumerate(sorted(kept, key=lambda r: (tier(r), calm(r))), 1)]


def selection_path(reports_dir, day):
    return Path(reports_dir) / f"{day}-selection.json"


def ended(entry, day, close):
    """Why ``entry`` ends on ``day`` with ``close`` (raw yen), or None."""
    if day > entry.cancel["until"]:
        return f"自動：監視の期限 {entry.cancel['until']} を過ぎた"
    if close is not None and "below" in entry.cancel and close < entry.cancel["below"]:
        return f"自動：終値 {yen(close)}円が {yen(entry.cancel['below'])}円を下回った"
    return None


def new_entry(row, day, history, earnings):
    """An entry for the chosen ``row`` from its cached bars ``history`` (today's bar last)."""
    raw, adjusted = history[-1][5], history[-1][4]
    scale = raw / adjusted if adjusted else 1.0
    low20 = min(b[3] for b in history[-SMA_DAYS:]) * scale
    sma20 = sum(b[4] for b in history[-SMA_DAYS:]) / SMA_DAYS * scale
    below = float(tick_floor(low20 * CANCEL_BELOW_LOW))
    estimate = (earnings or {}).get("estimated_date")
    per = "—" if row.get("forward_per") is None else f"{row['forward_per']:.1f}"
    pbr = "—" if row.get("pbr") is None else f"{row['pbr']:.1f}"
    change = "" if row.get("change_20_pct") is None else f"。20日で{row['change_20_pct']:+.1f}%"
    source = f"自動：業績と下がりにくさで選んだ{row['rank']}番目"
    note = (f"過去60日で、3日以内に−5%まで下げた日は{row['fall_pct']:.0f}%、1日の値幅は{row['range_pct']:.1f}%。"
            f"20日平均（約{yen(round(sma20))}円）より下で買う。"
            + (f"次の決算 {estimate.month}/{estimate.day}{'（会社発表）' if earnings.get('basis') == 'announced' else 'ごろ'}。" if estimate else "")
            + f"100株で約{round(raw * 100 / 10000):,}万円")
    return watch.Entry.from_json(dict(
        code=row["code"], name=row["name"], added_on=str(day),
        reasons=[f"{source}（{day}、予想PER{per}・PBR{pbr}）{change}"], breaks=list(BREAKS),
        buy=dict(below_sma=SMA_DAYS), cancel=dict(below=below, until=str(day + timedelta(days=WATCH_DAYS))),
        plan=dict(DEFAULT_PLAN, set_on=str(day)), max_loss_yen=None, note=note))


def fill(watchlist_path, top, cache, day, held, supply_root="data/supply", earnings_for=None, reports_dir=None,
         types_for=None):
    """Update the watchlist file for ``day``; return (added entries, removed entries). ``types_for(codes)`` gives
    ``{code: types}`` (``stock_types.types_for`` from the cached prices and statements by default)."""
    day = date.fromisoformat(str(day))
    rules, entries = watch.load(watchlist_path)
    before = json.dumps([e.to_json() for e in entries], ensure_ascii=False)
    active = [e for e in entries if e.removed_on is None and e.added_on <= day]
    pool = (top or {}).get("pool") or []
    bars = recent_bars(cache, sorted({e.code for e in active} | {r["code"] for r in pool}), day)
    removed = []

    def drop(entry, why):
        entry.removed_on, entry.removed_reason = day, why
        removed.append(entry)

    for e in active:
        history = bars.get(e.code, [])
        why = ended(e, day, history[-1][5] if history and history[-1][0] == day else None)
        if why:
            drop(e, why)
    chosen = choose(pool, bars, day)
    types = {}
    if chosen:
        types_for = types_for or (lambda codes: stock_types.types_for(supply_root, cache, codes, day))
        types = types_for(sorted({r["code"] for r in chosen} | {e.code for e in active}))
        chosen = [dict(r, types=list(types.get(r["code"], []))) for r in chosen]
    down = {c for c, t in types.items() if set(t) & set(stock_types.AVOID)}
    if reports_dir is not None and chosen:
        publish(selection_path(reports_dir, day), json.dumps(
            dict(as_of=str(day), pool=len(pool), rows=chosen, types={c: list(t) for c, t in sorted(types.items())}),
            ensure_ascii=False, indent=1) + "\n")
    added = []
    if chosen:  # without prices or a saved pool the list is left as it is
        earnings_for = earnings_for or (lambda code: earnings_from_cache(supply_root, code, day))
        staying = [e for e in entries if e.removed_on is None and (not is_automatic(e) or e.code in held)]
        out = {e.code for e in staying} | {e.code for e in removed} | set(held)
        room, sectors, wanted = rules["max_entries"] - len(staying) if rules["auto_fill"] else 0, {}, {}
        for row in chosen:
            if len(wanted) >= room:
                break
            sector = row.get("sector")
            if row["code"] in out or row["code"] in down or (sector and sectors.get(sector, 0) >= MAX_PER_SECTOR):
                continue
            earnings = earnings_for(row["code"])
            if in_plan(earnings, day, DEFAULT_PLAN["max_sessions"]):
                continue
            sectors[sector] = sectors.get(sector, 0) + 1
            wanted[row["code"]] = (row, earnings)
        for e in [e for e in entries if e.removed_on is None and is_automatic(e) and e.code not in held]:
            if e.code in down:
                drop(e, f"自動：{stock_types.mark(types[e.code])}になった")
                continue
            if e.code not in wanted:
                drop(e, "自動：業績と下がりにくさの今日の上位に入らなかった")
                continue
            row, earnings = wanted.pop(e.code)
            fresh = new_entry(row, day, bars[e.code], earnings)
            e.reasons, e.note = fresh.reasons, fresh.note
            if {k: v for k, v in e.plan.items() if k != "set_on"} != DEFAULT_PLAN:
                e.plan = fresh.plan
        for row, earnings in wanted.values():
            entry = new_entry(row, day, bars[row["code"]], earnings)
            entries.append(entry)
            added.append(entry)
    if json.dumps([e.to_json() for e in entries], ensure_ascii=False) != before:
        watch.save(watchlist_path, rules, entries)
    return added, removed


def run(reports_dir, watchlist_path, cache, day, supply_root="data/supply", dates=None):
    """``fill`` from the saved top 20 and the evening check of ``day`` (for the stocks held); ``dates``
    (``earnings_dates.Dates``) puts the announced results dates in place of the estimates."""
    from . import daily_picks

    day = date.fromisoformat(str(day))
    top = daily_picks.load(reports_dir, day)
    if top is None:
        raise ValueError(f"{day} の自動の上位20がありません（holdings top20）")
    report = Path(reports_dir) / f"{day}.json"
    held = set()
    if report.exists():
        held = {p["code"] for p in json.loads(report.read_text(encoding="utf-8")).get("positions", [])
                if not p.get("sold_on")}
    earnings_for = None if dates is None else lambda code: dates.apply(code, earnings_from_cache(supply_root, code, day))
    return fill(watchlist_path, top, cache, day, held, supply_root, earnings_for, reports_dir)
