"""Event-level replay of the mechanical swing setups fixed in docs/analysis/swing-setups/protocol.md.

Every TSE common stock is scanned after each close. A signal buys at the next session's open, a stop-market
order rests at the initial stop from the entry day, and close-based exits sell at the next open. Each trade is
compared with TOPIX over the same dates and with a random liquid stock traded under the same exit rules.
"""

from array import array
from math import isnan
import random
from statistics import fmean, median

RULE_VERSION = "swing-setups-v1"
COMMISSION = 0.0005
SLIP_OPEN = 0.001
SLIP_STOP = 0.002
MIN_TURNOVER_YEN = 3e8
MIN_PRICE_YEN = 200
WARMUP = 200  # SMA200 needs 200 sessions; no setup signals before the 200th session of the data
SEED = 20261201
BOOTSTRAP = 10_000
LOWER_PCT = 5 / 3  # one-sided 5% split over three setups
CUTOFF = "2026-07-01"  # Claude's knowledge cutoff is 2026-06

SETUPS = {
    "A": dict(name="ブレイクアウト", stop_atr=2.0, max_days=40, exit="low10"),
    "B": dict(name="上昇トレンドの押し目", stop_atr=3.0, max_days=10, exit="sma5"),
    "C": dict(name="ギャップアップの継続", stop_atr=None, max_days=30, exit="low10"),
    # v2 (docs/analysis/swing-setups/protocol-v2.md): forward data from 2026-12-01 only
    "A2": dict(name="ブレイクアウト（TOPIX が SMA200 より上）", stop_atr=2.0, max_days=40, exit="low10",
               entry="A", regime=True),
    "C2": dict(name="ギャップアップの継続（損切り 2×ATR20）", stop_atr=2.0, max_days=30, exit="low10", entry="C"),
}
V1 = ("A", "B", "C")
NAN = float("nan")


class Series:
    """One issue's traded sessions (bars without a price are skipped) and its indicators."""

    COLUMNS = ("o", "h", "l", "c", "v", "va", "raw", "ul", "ll")

    def __init__(self, code):
        self.code = code
        self.s = array("i")
        for name in self.COLUMNS:
            setattr(self, name, array("d"))

    def append(self, session, row):
        o, h, l, c, v, va, raw, ul, ll = row
        if None in (o, h, l, c, raw) or not (0 < l <= min(o, c) and max(o, c) <= h):
            return
        self.s.append(session)
        for name, value in zip(self.COLUMNS, (o, h, l, c, v or 0.0, va or 0.0, raw, ul, ll)):
            getattr(self, name).append(float(value))

    def __len__(self):
        return len(self.s)

    def compute(self):
        n, c, h, l, v = len(self), self.c, self.h, self.l, self.v
        self.sma5, self.sma50, self.sma200 = (rolling_mean(c, w) for w in (5, 50, 200))
        tr = array("d", [NAN] * n)
        for i in range(1, n):
            tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        self.atr20 = array("d", [NAN] * n)
        for i in range(20, n):
            self.atr20[i] = fmean(tr[i - 19:i + 1])
        self.rsi2 = rsi(c, 2)
        self.high20 = array("d", [NAN] * n)  # highest high of the 20 sessions before i
        self.low10 = array("d", [NAN] * n)  # lowest low of the 10 sessions before i
        self.volume20 = array("d", [NAN] * n)  # mean volume of the 20 sessions before i
        self.turnover20 = array("d", [NAN] * n)  # median turnover of the 20 sessions up to i
        for i in range(n):
            if i >= 20:
                self.high20[i] = max(h[i - 20:i])
                self.volume20[i] = fmean(v[i - 20:i])
            if i >= 10:
                self.low10[i] = min(l[i - 10:i])
            if i >= 19:
                self.turnover20[i] = median(self.va[i - 19:i + 1])
        return self


def rolling_mean(values, window):
    out, total = array("d", [NAN] * len(values)), 0.0
    for i, value in enumerate(values):
        total += value
        if i >= window:
            total -= values[i - window]
        if i >= window - 1:
            out[i] = total / window
    return out


def rsi(closes, period):
    """Wilder's RSI; the first average is the simple mean of the first ``period`` changes."""
    out = array("d", [NAN] * len(closes))
    if len(closes) <= period:
        return out
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gain = fmean(max(x, 0) for x in changes[:period])
    loss = fmean(max(-x, 0) for x in changes[:period])
    for i in range(period, len(closes)):
        if i > period:
            x = changes[i - 1]
            gain = (gain * (period - 1) + max(x, 0)) / period
            loss = (loss * (period - 1) + max(-x, 0)) / period
        out[i] = 50.0 if gain == loss == 0 else 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return out


def location(sr, i):
    span = sr.h[i] - sr.l[i]
    return 1.0 if span == 0 else (sr.c[i] - sr.l[i]) / span


def liquid(sr, i):
    return sr.turnover20[i] >= MIN_TURNOVER_YEN and sr.raw[i] >= MIN_PRICE_YEN and sr.atr20[i] > 0


def signal(setup, sr, i):
    """Whether the close of bar ``i`` meets the setup's entry conditions (liquidity is checked separately)."""
    c = sr.c[i]
    setup = SETUPS[setup].get("entry", setup)
    if setup == "A":
        return (c > sr.high20[i] and c > sr.sma50[i] > sr.sma200[i]
                and sr.v[i] >= 1.5 * sr.volume20[i] and location(sr, i) >= 0.5)
    if setup == "B":
        return c > sr.sma200[i] and sr.sma50[i] > sr.sma200[i] and sr.rsi2[i] < 10
    if setup == "C":
        return (i >= 1 and sr.o[i] >= sr.c[i - 1] * 1.04 and c >= sr.o[i]
                and sr.v[i] >= 3 * sr.volume20[i] and location(sr, i) >= 0.5)
    raise ValueError(setup)


def initial_stop(setup, sr, i, entry, atr_multiple=None):
    multiple = atr_multiple if atr_multiple is not None else SETUPS[setup]["stop_atr"]
    if multiple is None:
        return sr.l[i]
    return entry - multiple * sr.atr20[i]


def close_exit(setup, sr, k):
    if SETUPS[setup]["exit"] == "sma5":
        return sr.c[k] > sr.sma5[k]
    return sr.c[k] < sr.low10[k]


def simulate(setup, sr, i, last_session, atr_multiple=None):
    """Trade the signal at bar ``i``. Returns ``(trade, None)`` or ``(None, reason it did not fill)``."""
    j = i + 1
    if j >= len(sr) or sr.s[j] != sr.s[i] + 1:
        return None, "翌営業日の日足なし"
    if sr.v[j] <= 0:
        return None, "出来高0"
    if sr.ul[j] and sr.o[j] == sr.l[j]:
        return None, "ストップ高で約定せず"
    entry = sr.o[j]
    stop = initial_stop(setup, sr, i, entry, atr_multiple)
    if isnan(stop) or stop >= entry:
        return None, "損切り値が仕掛け値以上"
    worst, best = entry, entry
    pending, exit_ = None, None
    k = j
    while k < len(sr):
        locked = sr.ll[k] and sr.h[k] == sr.l[k]
        if not locked:
            if k == j:
                if sr.l[k] <= stop:
                    exit_ = (stop, "stop", "損切り（仕掛け日）")
            elif pending:
                exit_ = (sr.o[k], "open", pending)
            elif sr.o[k] <= stop:
                exit_ = (sr.o[k], "stop", "損切り（ギャップ）")
            elif sr.l[k] <= stop:
                exit_ = (stop, "stop", "損切り")
        if exit_:
            worst, best = min(worst, exit_[0]), max(best, exit_[0])
            break
        worst, best = min(worst, sr.l[k]), max(best, sr.h[k])
        if not pending:
            if close_exit(setup, sr, k):
                pending = "引け基準"
            elif k - j + 1 >= SETUPS[setup]["max_days"]:
                pending = "保有上限"
        k += 1
    if exit_ is None:
        k = len(sr) - 1
        exit_ = (sr.c[k], "open", "未決済" if sr.s[k] == last_session else "日足の途絶")
    price, kind, reason = exit_
    return dict(code=sr.code, signal_session=sr.s[i], entry_session=sr.s[j], exit_session=sr.s[k],
                entry=entry, stop=stop, exit=price, exit_kind=kind, exit_reason=reason,
                atr_multiple=(entry - stop) / sr.atr20[i], held=k - j + 1,
                mae_pct=100 * (worst / entry - 1), mfe_pct=100 * (best / entry - 1)), None


def net(trade, scale=1.0):
    """Return after costs and the R multiple. ``scale`` multiplies every cost."""
    cost_in = (COMMISSION + SLIP_OPEN) * scale
    cost_out = (COMMISSION + (SLIP_STOP if trade["exit_kind"] == "stop" else SLIP_OPEN)) * scale
    paid, received = trade["entry"] * (1 + cost_in), trade["exit"] * (1 - cost_out)
    return received / paid - 1, (received - paid) / (trade["entry"] - trade["stop"])


def topix_return(trade, sessions, topix):
    start = topix.get(sessions[trade["entry_session"]])
    end = topix.get(sessions[trade["exit_session"]])
    if not start or not end:
        return None
    later = end[0] if trade["exit_kind"] == "open" and trade["exit_reason"] not in ("未決済", "日足の途絶") else end[1]
    return later / start[0] - 1


def build(sessions, bars, masters):
    """Per-issue series with indicators and, per session, the issues eligible for a trade."""
    series = {}
    for g, (_, rows) in enumerate(bars()):
        for code, row in rows.items():
            series.setdefault(code, Series(code)).append(g, row)
    for sr in series.values():
        sr.compute()
    pool = {}
    for sr in series.values():
        for i, g in enumerate(sr.s):
            month = masters.get(f"{sessions[g]:%Y-%m}", {})
            if sr.code in month and liquid(sr, i):
                pool.setdefault(g, []).append((sr, i))
    return series, pool


def regime(sessions, topix):
    """Per session index: TOPIX close above its 200-session mean (that close included)."""
    closes, out = [], {}
    for g, day in enumerate(sessions):
        bar = topix.get(day)
        closes.append(bar[1] if bar else None)
        window = closes[-200:]
        if len(window) == 200 and None not in window:
            out[g] = closes[-1] > fmean(window)
    return out


def replay(sessions, series, pool, topix, last_signal=None, setups=V1):
    """All signals and trades of every setup, each with its TOPIX and random-stock comparison."""
    rng = random.Random(SEED)
    last_session = len(sessions) - 1
    last_signal = len(sessions) - 2 if last_signal is None else last_signal
    trades = {setup: [] for setup in setups}
    unfilled = {setup: {} for setup in setups}
    busy = {}
    above = regime(sessions, topix) if any(SETUPS[s].get("regime") for s in setups) else {}
    for setup in setups:
        for g in range(WARMUP - 1, last_signal + 1):
            if SETUPS[setup].get("regime") and not above.get(g):
                continue
            for sr, i in sorted(pool.get(g, []), key=lambda item: item[0].code):
                if not signal(setup, sr, i):
                    continue
                if sr.s[i] <= busy.get((setup, sr.code), -1):
                    continue
                trade, reason = simulate(setup, sr, i, last_session)
                if trade is None:
                    unfilled[setup][reason] = unfilled[setup].get(reason, 0) + 1
                    continue
                busy[setup, sr.code] = trade["exit_session"]
                trade["topix"] = topix_return(trade, sessions, topix)
                trade["placebo"] = placebo(setup, trade, pool.get(g, []), last_session, rng)
                trades[setup].append(trade)
    return trades, unfilled


def placebo(setup, trade, candidates, last_session, rng):
    others = [item for item in candidates if item[0].code != trade["code"]]
    for _ in range(20):
        if not others:
            return None
        sr, i = rng.choice(others)
        result, _ = simulate(setup, sr, i, last_session, trade["atr_multiple"])
        if result is not None:
            return dict(code=sr.code, ret=net(result)[0])
    return None


def lower_bound(groups, rng, pct=LOWER_PCT):
    """Month-clustered bootstrap: the ``pct`` percentile of the pooled mean."""
    sums = [(sum(v), len(v)) for v in groups.values() if v]
    if not sums:
        return None
    draws = []
    for _ in range(BOOTSTRAP):
        total = count = 0
        for _ in sums:
            s, n = sums[rng.randrange(len(sums))]
            total, count = total + s, count + n
        draws.append(total / count)
    draws.sort()
    return draws[int(len(draws) * pct / 100)]


def summarize(setup, trades, unfilled, sessions):
    rng = random.Random(SEED)
    month = lambda t: f"{sessions[t['entry_session']]:%Y-%m}"
    year = lambda t: sessions[t["entry_session"]].year
    rets = [net(t)[0] for t in trades]
    stats = {}

    def grouped(values):
        groups = {}
        for t, v in values:
            groups.setdefault(month(t), []).append(v)
        return groups

    def block(pairs):
        values = [v for _, v in pairs]
        if not values:
            return dict(trades=0, mean_pct=None, lower_pct=None)
        bound = lower_bound(grouped(pairs), rng)
        return dict(trades=len(values), mean_pct=100 * fmean(values), lower_pct=100 * bound)

    stats["return"] = block(list(zip(trades, rets)))
    stats["excess_topix"] = block([(t, r - t["topix"]) for t, r in zip(trades, rets) if t["topix"] is not None])
    stats["excess_placebo"] = block([(t, r - t["placebo"]["ret"]) for t, r in zip(trades, rets) if t["placebo"]])
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    doubled = [net(t, 2)[0] for t in trades]
    years = {}
    for t, r in zip(trades, rets):
        years.setdefault(year(t), []).append(r)
    after = [(r, t) for t, r in zip(trades, rets) if str(sessions[t["entry_session"]]) >= CUTOFF]
    kinds = {}
    for t in trades:
        kinds[t["exit_reason"]] = kinds.get(t["exit_reason"], 0) + 1
    summary = dict(
        setup=setup, name=SETUPS[setup]["name"], trades=len(trades), unfilled=unfilled,
        win_rate_pct=100 * len(wins) / len(rets) if rets else None,
        average_win_pct=100 * fmean(wins) if wins else None,
        average_loss_pct=100 * fmean(losses) if losses else None,
        profit_factor=sum(wins) / -sum(losses) if losses and sum(losses) < 0 else None,
        mean_r=fmean(net(t)[1] for t in trades) if trades else None,
        mean_held_sessions=fmean(t["held"] for t in trades) if trades else None,
        mean_mae_pct=fmean(t["mae_pct"] for t in trades) if trades else None,
        mean_mfe_pct=fmean(t["mfe_pct"] for t in trades) if trades else None,
        mean_return_double_cost_pct=100 * fmean(doubled) if doubled else None,
        exits=kinds, by_year={str(y): dict(trades=len(v), mean_pct=100 * fmean(v)) for y, v in sorted(years.items())},
        after_cutoff=dict(trades=len(after), mean_pct=100 * fmean(r for r, _ in after) if after else None,
                          mean_excess_topix_pct=100 * fmean(r - t["topix"] for r, t in after if t["topix"] is not None)
                          if any(t["topix"] is not None for _, t in after) else None),
        **stats)
    positive = lambda block: block["mean_pct"] is not None and block["mean_pct"] > 0 and block["lower_pct"] > 0
    criteria = {
        "1_trades_300": len(trades) >= 300,
        "2_return_positive": positive(stats["return"]),
        "3_beats_topix": positive(stats["excess_topix"]),
        "4_beats_random": positive(stats["excess_placebo"]),
        "5_four_of_five_years": sum(v["mean_pct"] > 0 for v in summary["by_year"].values()) >= 4,
        "6_double_cost_positive": bool(doubled) and fmean(doubled) > 0,
    }
    summary["criteria"] = criteria
    summary["adopted"] = all(criteria.values())
    return summary


def run(data_root, out_root):
    """Replay every setup on the cached data and write ``results.json`` and ``trades.csv``."""
    import csv
    from hashlib import sha256
    import json
    from pathlib import Path

    from .review import version_info
    from .swing_data import load

    sessions, bars, masters, topix = load(data_root)
    series, pool = build(sessions, bars, masters)
    trades, unfilled = replay(sessions, series, pool, topix)
    protocol = Path(__file__).resolve().parent.parent / "docs/analysis/swing-setups/protocol.md"
    report = dict(**version_info(), rule_version=RULE_VERSION,
                  protocol_sha256=sha256(protocol.read_bytes()).hexdigest(),
                  data=dict(first_session=str(sessions[0]), last_session=str(sessions[-1]),
                            first_signal=str(sessions[WARMUP - 1]), last_signal=str(sessions[-2]),
                            sessions=len(sessions), issues=len(series)),
                  costs=dict(commission=COMMISSION, slip_open=SLIP_OPEN, slip_stop=SLIP_STOP),
                  setups={s: summarize(s, trades[s], unfilled[s], sessions) for s in V1})
    out = Path(out_root)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    with open(out / "trades.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["setup", "code", "signal_date", "entry_date", "exit_date", "entry", "stop", "exit",
                         "exit_reason", "held", "return_pct", "r_multiple", "topix_pct", "placebo_code",
                         "placebo_pct", "mae_pct", "mfe_pct"])
        for setup in V1:
            for t in trades[setup]:
                ret, r = net(t)
                writer.writerow([setup, t["code"], sessions[t["signal_session"]], sessions[t["entry_session"]],
                                 sessions[t["exit_session"]], round(t["entry"], 4), round(t["stop"], 4),
                                 round(t["exit"], 4), t["exit_reason"], t["held"], round(100 * ret, 4),
                                 round(r, 4), None if t["topix"] is None else round(100 * t["topix"], 4),
                                 (t["placebo"] or {}).get("code"),
                                 None if not t["placebo"] else round(100 * t["placebo"]["ret"], 4),
                                 round(t["mae_pct"], 3), round(t["mfe_pct"], 3)])
    return report
