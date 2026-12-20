"""Limit buys and the market's day on Bank of Japan decisions and after US releases (mini-swing-v12,
docs/analysis/mini-swing/protocol-v12.md). The measures and the rule are those of ``event_days``."""

from bisect import bisect_left, bisect_right
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
import json
from pathlib import Path
from statistics import fmean

from . import event_days as ev, minute_swing as mw, us_overnight

VERSION = "mini-swing-v12"
FOLDER = Path("docs/analysis/mini-swing")
US = {"fomc": "FOMC", "us_jobs": "雇用統計", "us_cpi": "CPI"}
DAILY = ("intraday", "size", "range")


def sessions_of(sessions, boj, us):
    """``{name: Tokyo sessions}``: a BoJ decision on its own day, a US release on the next Tokyo session."""
    last = sessions[-1]
    out = {"日銀": {d for d in boj if (i := bisect_left(sessions, d)) < len(sessions) and sessions[i] == d}}
    for key, name in US.items():
        out[name] = {sessions[bisect_right(sessions, d)] for d in us[key] if sessions[0] <= d < last}
    return out


def market_days(root, supply_root):
    """Per session the liquid stocks' mean gap, move from the open, its size and the mean range, as fractions."""
    from .swing_data import load

    _, bars, _, _ = load(root, ev.DAILY_FIRST - timedelta(days=10), mw.LAST_BUY)
    out, prev = [], {}
    for day, rows in bars():
        sectors = us_overnight.read_sectors(supply_root, day) or {}
        seen = [(b[0] / p[3] - 1, b[3] / b[0] - 1, (b[1] - b[2]) / p[3]) for c, p in prev.items()
                if (p[5] or 0) >= ev.MIN_TURNOVER and p[3] and sectors.get(c) not in (None, "9999")
                and (b := rows.get(c)) and None not in b[:4]]
        if seen and day >= ev.DAILY_FIRST:
            gap, intraday, spread = (fmean(v) for v in zip(*seen))
            out.append(dict(day=day, gap=gap, intraday=intraday, size=abs(intraday), range=spread))
        prev = rows
    return out


def halves(book, minute_root):
    """Mean range of the morning and of the afternoon, in % of the first price, over the orders of ``book``."""
    rows, _ = mw.replay({d: [(c, float("inf"), b) for c, _, b in made] for d, made in book.items()}, minute_root)
    spread = lambda part, first: 100 * (max(b[2] for b in part) - min(b[3] for b in part)) / first
    split = [([b for b in r["bars"] if b[0] < mw.AFTERNOON], [b for b in r["bars"] if b[0] >= mw.AFTERNOON]) for r in rows]
    return {name: round(fmean(spread(p[k], p[0][0][1]) for p in split if p[0] and p[1]), 2)
            for k, name in enumerate(("前場", "後場"))}


def run(root, out, supply_root="data/supply", store="data/plan-test", minute_root="data/minute"):
    boj = [date.fromisoformat(d) for d in json.loads((FOLDER / "boj-dates-2017-2026.json").read_text())["dates"]]
    saved = json.loads((FOLDER / "us-release-dates.json").read_text())
    us = {k: [date.fromisoformat(d) for d in saved[k]] for k in US}
    with ProcessPoolExecutor(1) as pool:
        waiting = pool.submit(market_days, root, supply_root)
        notes = {}
        book, _ = mw.orders(root, supply_root, store, notes=notes)
        rows, count = ev.measure(book, notes, minute_root)
        market = waiting.result()
    on = sessions_of([m["day"] for m in market], boj, us)
    on["米国の発表"] = on["FOMC"] | on["雇用統計"] | on["CPI"]
    usual = [r for r in rows if r["day"] not in on["日銀"] | on["米国の発表"]]
    group = lambda name: [r for r in rows if r["day"] in on[name]]
    calm = [m for m in market if m["day"] not in on["日銀"] | on["FOMC"]]
    pick = lambda part, k: [(m["day"], m[k]) for m in part]
    of = lambda name: [m for m in market if m["day"] in on[name]]
    sha = (FOLDER / "protocol-v12-sha256.txt").read_text().split()[0]
    result = dict(
        version=VERSION, protocol_sha256=sha, counts=dict(orders=count, market_days=len(market),
                                                          both_boj_and_fomc=len(on["日銀"] & on["FOMC"])),
        verdicts=dict({f"指値 {k}": ev.compare(group(k), usual) for k in ("日銀", "米国の発表")},
                      **{f"市場 {k}": {m: ev.difference(pick(of(k), m), pick(calm, m), ev.DAILY_HALF) for m in DAILY}
                         for k in ("日銀", "FOMC")}),
        orders=dict({k: ev.describe(group(k)) for k in on}, ふだん=ev.describe(usual)),
        market={k: {m: round(100 * fmean(r[m] for r in part), 2) for m in ("gap", *DAILY)} | dict(days=len(part))
                for k, part in {**{k: of(k) for k in ("日銀", "FOMC")}, "ふだん": calm}.items()},
        half_day_range={k: halves({d: m for d, m in book.items() if (d in on["日銀"]) == flag}, minute_root)
                        for k, flag in (("日銀", True), ("ほかの日", False))})
    (Path(out) / "results-v12.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result
