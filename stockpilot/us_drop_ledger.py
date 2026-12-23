"""Forward ledger of idea 1 of docs/analysis/second-screen (protocol-v1, the user chose on 2026-12-23 to record it).

On a morning after the US market fell as a whole (S&P 500 -1.1% or less and the Dow -1.0% or less since the
previous Tokyo session), buy at the open the stocks that followed the US most (the top 20% by beta of the opening gap
on the S&P 500 over 250 sessions), among the 1,000 most traded general-market stocks that are on the Prime market and
cost at most 500,000 yen for 100 shares. Sold at the close of the 3rd session (day 1 = the day bought).

``record`` writes one file per session before the open, with or without a signal, so the days without one are on
file too. ``score`` reads the frozen files and the daily bars. On past data (seen, not a validation) the form gave
+0.63% / +1.64% to the 3rd close (2016-2023 / 2024-2026) but missed the fixed bar (t 1.98): it is judged only here,
once 30 signal days are on file. Nothing here trades.
"""

from bisect import bisect_left
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from statistics import fmean, stdev

from .files import publish
from .overseas import NEW_YORK
from .market import JAPAN
from .review import version_info

LEDGER_VERSION = "us-drop-v1"
SPX_MAX, DOW_MAX = -0.011, -0.010
TOP_SHARE = 0.2
UNIVERSE = 1000
TURNOVER_DAYS = 20
BETA_DAYS, BETA_MIN = 250, 175
MAX_YEN = 500_000
PRIME = "0111"
WAIT_UNTIL = time(8, 30)  # before this a missing US close is waited for; after it the latest known one is used
OPEN = time(9, 0)
TOUCH = -0.03
CHECKPOINT_DAYS = 30
US_CLOSE = time(16, 15)


def us_before(series, day):
    """(date, close) of the last observation strictly before the Tokyo date ``day``."""
    days = sorted(series)
    i = bisect_left(days, day) - 1
    return (days[i], series[days[i]]) if i >= 0 else (None, None)


def since_prev(series, day, previous):
    """Change of a US index between the last close before ``previous`` and the last close before ``day``."""
    (now_day, now), (then_day, then) = us_before(series, day), us_before(series, previous)
    if now is None or then is None:
        return None
    return dict(date=str(now_day), close=now, prev_date=str(then_day), prev_close=then,
                change=now / then - 1 if now_day != then_day else 0.0)


def beta(ys, xs):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < BETA_MIN:
        return None
    mx, my = fmean(p[0] for p in pairs), fmean(p[1] for p in pairs)
    var = sum((x - mx) ** 2 for x, _ in pairs)
    return sum((x - mx) * (y - my) for x, y in pairs) / var if var > 0 else None


def choose(sessions, rows, masters, spx, day):
    """The universe and the chosen stocks for ``day`` from the bars of the sessions before it.

    ``sessions``: Tokyo sessions up to the one before ``day``; ``rows``: {session: {code: bar}} with bars
    [o, h, l, c, vol, turnover, raw_close, ...]; ``masters``: {"YYYY-MM": {code: market}}; ``spx``: {date: close}."""
    last = sessions[-1]
    month = masters.get(f"{day:%Y-%m}") or masters.get(f"{last:%Y-%m}") or {}
    recent = sessions[-TURNOVER_DAYS:]
    turnover = {}
    for code in rows[last]:
        if code not in month:
            continue
        values = [rows[s][code][5] for s in recent if code in rows[s] and rows[s][code][5] is not None]
        if len(values) >= TURNOVER_DAYS * 0.8:
            turnover[code] = fmean(values)
    ranked = sorted(turnover, key=lambda c: -turnover[c])[:UNIVERSE]
    universe = [c for c in ranked if month.get(c) == PRIME and (rows[last][c][6] or 0) * 100 <= MAX_YEN
                and rows[last][c][6]]
    window = sessions[-BETA_DAYS - 1:]
    moves = [None] + [(since_prev(spx, s, p) or {}).get("change") for p, s in zip(window, window[1:])]
    betas = {}
    for code in universe:
        gaps = [None]
        for p, s in zip(window, window[1:]):
            a, b = rows[p].get(code), rows[s].get(code)
            gaps.append(b[0] / a[3] - 1 if a and b and a[3] and b[0] else None)
        value = beta(gaps, moves)
        if value is not None:
            betas[code] = value
    order = sorted(betas, key=lambda c: -betas[c])
    chosen = order[:max(1, round(len(order) * TOP_SHARE))] if order else []
    return universe, [dict(code=c, beta=round(betas[c], 4), prev_close=rows[last][c][6]) for c in chosen]


def record(data_root, out_root, day, now, fetch, cboe_series):
    """Write ``<out_root>/<day>.json`` before the open of ``day``. Returns the ledger, or None while waiting."""
    from .swing_data import load

    out = Path(out_root) / f"{day}.json"
    if out.exists():
        raise ValueError(f"{out} は記録済みです")
    if now >= datetime.combine(day, OPEN, JAPAN.timezone):
        raise ValueError(f"{day} は寄り付きを過ぎています")
    if now.date() != day:
        raise ValueError(f"{day} の記録はその日の寄り付き前の朝だけに作ります")
    known = [date.fromisoformat(d) for d in json.loads((Path(data_root) / "sessions.json").read_text())]
    before = [d for d in known if d < day]
    if not before:
        raise ValueError("前の営業日の日足がありません")
    previous = before[-1]
    ledger = dict(version=LEDGER_VERSION, date=str(day), made_at=now.isoformat(timespec="seconds"),
                  rule=dict(spx_max=SPX_MAX, dow_max=DOW_MAX, top_share=TOP_SHARE, universe=UNIVERSE,
                            market=PRIME, max_yen=MAX_YEN, beta_days=BETA_DAYS, exit="3日目の引け"),
                  previous_session=str(previous), code=version_info())
    us, missing = {}, []
    for key, name, scale in (("spx", "SPX", 1), ("dow", "DJX", 100)):
        try:
            series = {d: v for d, v in cboe_series(fetch, name, scale).items()
                      if datetime.combine(d, US_CLOSE, NEW_YORK) <= now}  # closes known at ``now`` only
            us[key] = (series, since_prev(series, day, previous))
        except (OSError, ValueError, KeyError) as err:
            missing.append(f"{name}: {err}")
    expected = day - timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= timedelta(days=1)
    stale = [k for k, (_, m) in us.items() if not m or m["date"] < str(expected)]
    if (missing or stale) and now.time() < WAIT_UNTIL:
        return None
    if missing or any(not m for _, m in us.values()):
        ledger.update(signal=None, reason="米国の値を読めない: " + "; ".join(missing or ["値なし"]), stocks=[],
                      universe=[])
    else:
        moves = {k: m for k, (_, m) in us.items()}
        ledger["us"] = {k: dict(v, change=round(v["change"], 6)) for k, v in moves.items()}
        ledger["signal"] = moves["spx"]["change"] <= SPX_MAX and moves["dow"]["change"] <= DOW_MAX
        ledger["stocks"], ledger["universe"] = [], []
        if ledger["signal"]:
            start = known[max(0, bisect_left(known, previous) - BETA_DAYS - 5)]
            sessions, bars, masters, _ = load(data_root, start, previous)
            rows = dict(bars())
            if sessions[-1] != previous:
                raise ValueError(f"日足が {previous} までそろっていません")
            universe, stocks = choose(sessions, rows, masters, us["spx"][0], day)
            ledger["universe"], ledger["stocks"] = universe, stocks
    publish(out, json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", exclusive=True)
    return ledger


def outcome(rows, sessions, day, code):
    """Open of ``day`` to the close of its 3rd session, the same day's close, and whether a low touched -3%."""
    if day not in sessions:
        return None
    i = sessions.index(day)
    if i + 2 >= len(sessions):
        return None
    bars = [rows[sessions[i + k]].get(code) for k in range(3)]
    if not all(bars) or not bars[0][0]:
        return None
    o = bars[0][0]
    return dict(day1=bars[0][3] / o - 1, day3=bars[2][3] / o - 1, touch=min(b[2] for b in bars) / o - 1 <= TOUCH)


def tstat(xs):
    return fmean(xs) / (stdev(xs) / len(xs) ** 0.5) if len(xs) > 2 and stdev(xs) > 0 else None


def score(data_root, out_root):
    from .swing_data import load

    files = sorted(p for p in Path(out_root).glob("????-??-??.json"))
    ledgers = [json.loads(p.read_text()) for p in files]
    signals = [x for x in ledgers if x.get("signal")]
    report = dict(version=LEDGER_VERSION, files=len(ledgers), signal_days=len(signals),
                  unknown_days=sum(1 for x in ledgers if x.get("signal") is None), days=[],
                  checkpoint_days=CHECKPOINT_DAYS)
    if signals:
        first = date.fromisoformat(signals[0]["date"])
        sessions, bars, _, _ = load(data_root, first, None)
        rows = dict(bars())
        report["data_through"] = str(sessions[-1]) if sessions else None
        for x in signals:
            day = date.fromisoformat(x["date"])
            chosen = [o for o in (outcome(rows, sessions, day, s["code"]) for s in x["stocks"]) if o]
            every = [o for o in (outcome(rows, sessions, day, c) for c in x["universe"]) if o]
            if not chosen or not every:
                report["days"].append(dict(date=x["date"], scored=False))
                continue
            report["days"].append(dict(
                date=x["date"], scored=True, stocks=len(chosen), day3_pct=round(100 * fmean(o["day3"] for o in chosen), 3),
                day1_pct=round(100 * fmean(o["day1"] for o in chosen), 3),
                vs_all_pct=round(100 * (fmean(o["day3"] for o in chosen) - fmean(o["day3"] for o in every)), 3),
                win_share=round(sum(o["day3"] > 0 for o in chosen) / len(chosen), 3),
                touch_share=round(sum(o["touch"] for o in chosen) / len(chosen), 3)))
    done = [d for d in report["days"] if d.get("scored")]
    if done:
        day3, vs = [d["day3_pct"] for d in done], [d["vs_all_pct"] for d in done]
        report["summary"] = dict(scored_days=len(done), day3_mean_pct=round(fmean(day3), 3), day3_t=tstat(day3),
                                 vs_all_mean_pct=round(fmean(vs), 3), vs_all_t=tstat(vs),
                                 touch_share=round(fmean(d["touch_share"] for d in done), 3))
        report["verdict"] = ("判定できる" if len(done) >= CHECKPOINT_DAYS else
                             f"記録中（{len(done)}/{CHECKPOINT_DAYS}日）")
    return report
