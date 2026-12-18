"""Keep the watchlist at its size: drop entries whose end condition was met, fill the rest from the day's screen.

The user asked on 2026-12-17 that the watchlist always hold 20 stocks (``rules.max_entries``), ranked with a buy
limit on the page (``watch_page``). Every evening after the holdings check this:

1. removes each watched stock whose close went below its ``cancel.below`` price or whose ``cancel.until`` passed
   (the reason is written in the entry, ``removed_on`` is the day);
2. adds stocks from the day's automatic top 20 and its reserve (``daily_picks``: the same screen, places 21-40)
   in the screen's order until the list is full, leaving out stocks held, already watched, removed that day,
   without 20 days of cached prices, moving less than 0.5% a day (``RANGE_MIN``), or whose estimated results date falls in the plan's holding days.

An added entry gets the terms the user chose for the four added by hand on 2026-12-17: buy while the close is below
its 20-day average, stop watching below about 5% under the 20-day low or after six weeks, and the mini swing plan
(+3% limit, -5% stop order, close of the 3rd session). None of this is validated; it keeps the list full.
"""

from datetime import date, timedelta
import json
from pathlib import Path

from . import watchlist as watch
from .daily_picks import DEFAULT_PLAN
from .watch_page import RANGE_MIN, daily_range, earnings_from_cache, recent_bars, tick_floor, yen

SMA_DAYS = 20
CANCEL_BELOW_LOW = 0.95
WATCH_DAYS = 42
BREAKS = ["業績予想の下方修正", "悪い開示（不祥事・大口の売りなど）"]


def ended(entry, day, close):
    """Why ``entry`` ends on ``day`` with ``close`` (raw yen), or None."""
    if day > entry.cancel["until"]:
        return f"自動：監視の期限 {entry.cancel['until']} を過ぎた"
    if close is not None and "below" in entry.cancel and close < entry.cancel["below"]:
        return f"自動：終値 {yen(close)}円が {yen(entry.cancel['below'])}円を下回った"
    return None


def new_entry(row, day, history, earnings, source):
    """An entry for screen row ``row`` from its cached bars ``history`` (today's bar last)."""
    raw, adjusted = history[-1][5], history[-1][4]
    scale = raw / adjusted if adjusted else 1.0
    low20 = min(b[3] for b in history[-SMA_DAYS:]) * scale
    sma20 = sum(b[4] for b in history[-SMA_DAYS:]) / SMA_DAYS * scale
    below = float(tick_floor(low20 * CANCEL_BELOW_LOW))
    per = "—" if row.get("forward_per") is None else f"{row['forward_per']:.1f}"
    pbr = "—" if row.get("pbr") is None else f"{row['pbr']:.1f}"
    change = "" if row.get("change_20_pct") is None else f"。20日で{row['change_20_pct']:+.1f}%"
    estimate = (earnings or {}).get("estimated_date")
    note = (f"自動で追加（{source}）。20日平均（約{yen(round(sma20))}円）より下の間は押し目の候補。"
            f"20日安値{yen(round(low20))}円の約5%下（{yen(below)}円）割れか期限でやめる。"
            + (f"次の決算 {estimate.month}/{estimate.day}ごろ。" if estimate else "")
            + f"100株で約{round(raw * 100 / 10000):,}万円")
    return watch.Entry.from_json(dict(
        code=row["code"], name=row["name"], added_on=str(day),
        reasons=[f"{source}（{day}、予想PER{per}・PBR{pbr}）{change}"], breaks=list(BREAKS),
        buy=dict(below_sma=SMA_DAYS), cancel=dict(below=below, until=str(day + timedelta(days=WATCH_DAYS))),
        plan=dict(DEFAULT_PLAN, set_on=str(day)), max_loss_yen=None, note=note))


def candidates(top):
    rows = [(r, f"自動の上位20の{r['place']}位") for r in top.get("entries", [])]
    rows += [(r, f"自動の上位20の控え{r['place']}位") for r in top.get("reserve", [])]
    return rows


def fill(watchlist_path, top, cache, day, held, supply_root="data/supply", earnings_for=None):
    """Update the watchlist file for ``day``; return (added entries, removed entries)."""
    day = date.fromisoformat(str(day))
    rules, entries = watch.load(watchlist_path)
    active = [e for e in entries if e.removed_on is None and e.added_on <= day]
    rows = candidates(top or {})
    bars = recent_bars(cache, sorted({e.code for e in active} | {r["code"] for r, _ in rows}), day)
    removed = []
    for e in active:
        history = bars.get(e.code, [])
        close = history[-1][5] if history and history[-1][0] == day else None
        why = ended(e, day, close)
        if why:
            e.removed_on, e.removed_reason = day, why
            removed.append(e)
    earnings_for = earnings_for or (lambda code: earnings_from_cache(supply_root, code, day))
    watched = {e.code for e in entries if e.removed_on is None or e.removed_on == day}
    room = rules["max_entries"] - sum(e.removed_on is None for e in entries)
    added = []
    for row, source in rows:
        if room <= 0:
            break
        code = row["code"]
        history = bars.get(code, [])
        if code in watched or code in held or len(history) < SMA_DAYS or history[-1][0] != day:
            continue
        if daily_range(history) < RANGE_MIN:
            continue
        earnings = earnings_for(code)
        estimate = (earnings or {}).get("estimated_date")
        if estimate is not None and 0 <= watch.weekdays_between(day, estimate) <= DEFAULT_PLAN["max_sessions"] + 1:
            continue
        entry = new_entry(row, day, history, earnings, source)
        entries.append(entry)
        watched.add(code)
        added.append(entry)
        room -= 1
    if added or removed:
        watch.save(watchlist_path, rules, entries)
    return added, removed


def run(reports_dir, watchlist_path, cache, day, supply_root="data/supply"):
    """``fill`` from the saved top 20 and the evening check of ``day`` (for the stocks held)."""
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
    return fill(watchlist_path, top, cache, day, held, supply_root)
