"""Forward ledger of the swing setups (docs/analysis/swing-setups/protocol-v2.md).

``record`` freezes, after each session's 17:00 JST data cut, every stock whose close met a setup's entry rules.
``score`` trades the frozen signals with the same execution model as the historical replay and reports the
interim numbers. Adoption is judged once, at the checkpoint the protocol fixes.
"""

from bisect import bisect_left
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import fmean

from . import swing
from .files import publish
from .market import JAPAN
from .review import version_info
from .swing_data import fetch, load

LEDGER_VERSION = "swing-ledger-v1"
START = date(2026, 12, 1)
DATA_START = date(2021, 12, 1)
WINDOW = 320  # sessions loaded before the first signal day: SMA200 plus room for the rolling windows
V2_LOWER_PCT = 2.5
MIN_CLOSED, MIN_MONTHS, DEADLINE = 300, 6, date(2027, 11, 30)


def _window(data_root, first, last):
    sessions = json.loads((Path(data_root) / "sessions.json").read_text())
    known = [date.fromisoformat(d) for d in sessions]
    start = known[max(0, bisect_left(known, first) - WINDOW)]
    sessions, bars, masters, topix = load(data_root, start, last)
    series, pool = swing.build(sessions, bars, masters)
    return sessions, series, pool, topix


def signals_on(day, sessions, pool, topix):
    g = sessions.index(day)
    above = swing.regime(sessions, topix).get(g)
    out = {}
    for setup, rule in swing.SETUPS.items():
        if rule.get("regime") and not above:
            out[setup] = []
            continue
        out[setup] = [dict(code=sr.code, close=sr.c[i], raw_close=sr.raw[i], atr20=sr.atr20[i], low=sr.l[i])
                      for sr, i in sorted(pool.get(g, []), key=lambda item: item[0].code)
                      if swing.signal(setup, sr, i)]
    return out, above


def record(source, data_root, ledger_root, day, now):
    target = Path(ledger_root) / f"{day}.json"
    if target.exists():
        raise ValueError(f"{day} は記録済みです。固定したシグナルは上書きしません")
    if day < START:
        raise ValueError(f"前向きの記録は {START} 以降です")
    if now < JAPAN.available_from(day):
        raise ValueError(f"{day} の日足はまだ確定していません")
    fetch(source, data_root, DATA_START, day, log=lambda message: None)
    sessions, series, pool, topix = _window(data_root, day, day)
    if sessions[-1] != day:
        raise ValueError(f"{day} は取引日ではありません")
    found, above = signals_on(day, sessions, pool, topix)
    bars_file = Path(data_root) / "bars" / f"{day}.json"
    following = day + timedelta(days=1)
    while following.weekday() >= 5:
        following += timedelta(days=1)
    ledger = dict(ledger_version=LEDGER_VERSION, rule_versions=dict(v1=swing.RULE_VERSION, v2="swing-setups-v2"),
                  date=str(day), recorded_at=now.isoformat(),
                  # Approximate: a holiday on the next weekday only makes the flag stricter.
                  late=now >= datetime.combine(following, time(9), JAPAN.timezone),
                  bars_sha256=sha256(bars_file.read_bytes()).hexdigest(), topix_above_sma200=above,
                  eligible=len(pool.get(len(sessions) - 1, [])), signals=found, **version_info())
    publish(target, json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", exclusive=True)
    return ledger


def check_saved(path, data_root, replay=True):
    """A saved day file is whole: every field ``score`` reads, its own date, and the hash of the bars it used."""
    path = Path(path)
    ledger = json.loads(path.read_text(encoding="utf-8"))
    required = ("ledger_version", "rule_versions", "date", "recorded_at", "late", "bars_sha256",
                "topix_above_sma200", "eligible", "signals")
    missing = [k for k in required if k not in ledger]
    if missing:
        raise ValueError(f"{path.name}: 項目がありません: {missing}")
    if ledger["date"] != path.stem or ledger["ledger_version"] != LEDGER_VERSION:
        raise ValueError(f"{path.name}: date か ledger_version が不正です")
    if not isinstance(ledger["signals"], dict) or set(ledger["signals"]) != set(swing.SETUPS) or \
            not all(isinstance(v, list) for v in ledger["signals"].values()):
        raise ValueError(f"{path.name}: signals が型 {sorted(swing.SETUPS)} ごとの一覧になっていません")
    bars = Path(data_root) / "bars" / f"{path.stem}.json"
    if not bars.exists() or sha256(bars.read_bytes()).hexdigest() != ledger["bars_sha256"]:
        raise ValueError(f"{path.name}: 使った日足（{bars}）のハッシュと一致しません")
    if replay:  # the signals must follow from the saved bars, as ``score`` checks them later
        day = date.fromisoformat(path.stem)
        sessions, _, pool, topix = _window(data_root, day, day)
        again, above = signals_on(day, sessions, pool, topix)
        frozen = {k: [row["code"] for row in v] for k, v in ledger["signals"].items()}
        if frozen != {k: [row["code"] for row in v] for k, v in again.items()} or above != ledger["topix_above_sma200"]:
            raise ValueError(f"{path.name}: 保存した日足から計算し直したシグナルと一致しません")
    return ledger


def score(data_root, ledger_root):
    days = sorted(date.fromisoformat(p.stem) for p in Path(ledger_root).glob("????-??-??.json"))
    if not days:
        return dict(days=0)
    sessions, series, pool, topix = _window(data_root, days[0], None)
    last = len(sessions) - 1
    rng = random.Random(swing.SEED)
    trades = {setup: [] for setup in swing.SETUPS}
    waiting = {setup: 0 for setup in swing.SETUPS}
    mismatched, busy = [], {}
    for day in days:
        ledger = json.loads((Path(ledger_root) / f"{day}.json").read_text(encoding="utf-8"))
        g = sessions.index(day)
        again, _ = signals_on(day, sessions, pool, topix)
        for setup in swing.SETUPS:
            frozen = [row["code"] for row in ledger["signals"][setup]]
            if frozen != [row["code"] for row in again[setup]]:
                mismatched.append(f"{day} {setup}")
            for code in frozen:
                sr = series.get(code)
                i = bisect_left(sr.s, g) if sr else 0
                if not sr or i >= len(sr) or sr.s[i] != g:
                    mismatched.append(f"{day} {setup} {code}: 判断日の日足なし")
                    continue
                if sr.s[i] <= busy.get((setup, code), -1):
                    continue
                if i + 1 >= len(sr):
                    waiting[setup] += 1  # the entry session is not in the data yet
                    continue
                trade, _ = swing.simulate(setup, sr, i, last)
                if trade is None:
                    continue
                busy[setup, code] = trade["exit_session"]
                trade["topix"] = swing.topix_return(trade, sessions, topix)
                trade["placebo"] = swing.placebo(setup, trade, pool.get(g, []), last, rng)
                trades[setup].append(trade)
    report = dict(**version_info(), ledger_version=LEDGER_VERSION, days=len(days), first=str(days[0]),
                  last=str(days[-1]), data_through=str(sessions[-1]), signals_changed_since_recorded=mismatched,
                  setups={setup: summary(setup, trades[setup], waiting[setup], sessions) for setup in swing.SETUPS})
    report["note"] = "途中経過。採否は protocol-v2.md の判定時期（1回だけ）に決める"
    return report


def summary(setup, trades, waiting, sessions):
    closed = [t for t in trades if t["exit_reason"] != "未決済"]
    rng = random.Random(swing.SEED)
    lower = V2_LOWER_PCT if setup not in swing.V1 else swing.LOWER_PCT
    month = lambda t: f"{sessions[t['entry_session']]:%Y-%m}"

    def block(pairs):
        if not pairs:
            return dict(trades=0, mean_pct=None, lower_pct=None)
        groups = {}
        for t, v in pairs:
            groups.setdefault(month(t), []).append(v)
        return dict(trades=len(pairs), mean_pct=100 * fmean(v for _, v in pairs),
                    lower_pct=100 * swing.lower_bound(groups, rng, lower))

    rets = [(t, swing.net(t)[0]) for t in closed]
    months = sorted({month(t) for t in closed})
    return dict(
        name=swing.SETUPS[setup]["name"], entered=len(trades), closed=len(closed), open=len(trades) - len(closed),
        awaiting_entry=waiting, entry_months=len(months), lower_percentile=lower,
        checkpoint_reached=len(closed) >= MIN_CLOSED and len(months) >= MIN_MONTHS,
        win_rate_pct=100 * sum(r > 0 for _, r in rets) / len(rets) if rets else None,
        mean_r=fmean(swing.net(t)[1] for t in closed) if closed else None,
        mean_return_double_cost_pct=100 * fmean(swing.net(t, 2)[0] for t in closed) if closed else None,
        open_mark_to_market_pct=100 * fmean(swing.net(t)[0] for t in trades if t["exit_reason"] == "未決済")
        if len(trades) > len(closed) else None,
        **{"return": block(rets),
           "excess_topix": block([(t, r - t["topix"]) for t, r in rets if t["topix"] is not None]),
           "excess_placebo": block([(t, r - t["placebo"]["ret"]) for t, r in rets if t["placebo"]])})
