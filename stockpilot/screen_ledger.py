"""Forward ledger of the whole candidate-screen ranking.

``record`` freezes, once per trading day, the score and factor ranks of every stock that passed the screen's
filters (``<root>/<date>.json``, small enough for git) and the raw bulk inputs it was computed from
(``<data>/<date>.json.gz``, outside git, tied to the ledger by a hash). ``score`` later compares each frozen
ranking with what the stocks actually did, so a rule version is judged on hundreds of stocks a day instead of the
handful held in the trading ledger.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
import fcntl
import gzip
import json
import os
from pathlib import Path
from statistics import fmean
import tempfile

from .candidates import (FACTORS, RULE_VERSION, ScreenRules, Snapshots, gather, open_to_close, percentile_ranks,
                         recent_sessions, screen_candidates, sessions_between)
from .files import publish, sync_folder
from .forward import SESSION_OPEN
from .market import JAPAN, Issue, MarketDataError, PriceSnapshot, Valuation
from .quantitative import HORIZONS, digest
from .review import version_info

LEDGER_VERSION = "screen-ledger-v1"
LEDGER_START = date(2026, 12, 1)  # declared start; earlier days are never back-filled
COLUMNS = ("score", *(f"{f}_rank" for f in FACTORS), *(f"{f}_raw" for f in FACTORS), "sector", "close")
PRICE_FIELDS = ("close", "adjusted_close", "turnover", "adjusted_open")
VALUE_FIELDS = ("eps", "forward_eps", "per", "forward_per", "pbr", "roe", "forward_roe", "market_cap")
QUANTILES = 5


def number(value):
    return None if value is None else str(value)


def decimal(value):
    return None if value is None else Decimal(value)


def pack_raw(day, issues, snapshots, valuations, dates):
    """JSON form of the screen's inputs, limited to the issues in scope (the only ones the screen reads)."""
    scope = {c: i for c, i in issues.items() if i.in_scope}
    return dict(
        date=str(day), session_dates={str(k): v for k, v in dates.items()},
        issues={c: [i.name, i.sector] for c, i in sorted(scope.items())},
        prices={str(k): {c: [number(getattr(s, f)) for f in PRICE_FIELDS]
                         for c, s in sorted(rows.items()) if c in scope}
                for k, rows in snapshots.items()},
        valuations={str(k): {c: [number(getattr(v, f)) for f in VALUE_FIELDS]
                             for c, v in sorted(rows.items()) if c in scope}
                    for k, rows in valuations.items()})


def unpack_raw(raw):
    issues = {c: Issue(name, True, sector) for c, (name, sector) in raw["issues"].items()}
    snapshots = {int(k): {c: PriceSnapshot(*map(decimal, v)) for c, v in rows.items()}
                 for k, rows in raw["prices"].items()}
    valuations = {int(k): {c: Valuation(*map(decimal, v)) for c, v in rows.items()}
                  for k, rows in raw["valuations"].items()}
    return issues, snapshots, valuations


def rules_from(saved):
    fields = dict(saved)
    for key in ("min_turnover_yen", "max_lot_cost_yen"):
        fields[key] = decimal(fields[key])
    return ScreenRules(**fields)


def replay(raw, saved_rules):
    """Recompute the frozen screen from its raw inputs."""
    issues, snapshots, valuations = unpack_raw(raw)
    return screen_candidates(date.fromisoformat(raw["date"]), issues, snapshots, valuations, rules_from(saved_rules))


def ledger_rows(result):
    rows = {}
    for code, row in sorted(result["scored"].items()):
        raw = [None if row["raw"][f] is None else round(row["raw"][f], 6) for f in FACTORS]
        rows[code] = [row["score"], *(row["ranks"][f] for f in FACTORS), *raw, row["sector"], row["close"]]
    return rows


def next_session_open(source, day):
    ahead = source.calendar(day + timedelta(days=1), day + timedelta(days=14))
    return datetime.combine(min(d for d, trading in ahead.items() if trading), SESSION_OPEN, JAPAN.timezone)


def record(source, day, now, rules=ScreenRules()):
    """Return ``(ledger, raw)`` for ``day``. Raises ``ValueError`` when the day cannot be frozen yet."""
    if now < JAPAN.available_from(day):
        raise ValueError("日足の配信目安（17時）以降に実行してください")
    sessions = recent_sessions(source, day)
    if not sessions or sessions[-1] != day:
        raise ValueError(f"{day} は取引日ではありません")
    cache = Snapshots(source)
    issues, snapshots, valuations, dates = gather(cache, sessions, len(sessions) - 1, rules)
    result = screen_candidates(day, issues, snapshots, valuations, rules)
    if result["status"] == "insufficient_data":
        raise ValueError(f"{day} の日足またはバリュエーションがまだ揃っていません")
    raw = pack_raw(day, issues, snapshots, valuations, dates)
    ledger = dict(
        ledger_version=LEDGER_VERSION, date=str(day), recorded_at=now.isoformat(),
        late=now >= next_session_open(source, day), **version_info(),
        rule_version=RULE_VERSION, rules=rules.to_json(), raw_sha256=digest(raw),
        status=result["status"], eligible=result.get("eligible", 0), excluded=result.get("excluded", {}),
        top=[c["code"] for c in result.get("candidates", [])], columns=list(COLUMNS),
        rows=ledger_rows(result) if result.get("scored") else {})
    return ledger, raw


def due_days(sessions, recorded, now, limit=5, start=LEDGER_START):
    """Sessions whose 17:00 data cut has passed but that are not recorded yet, the latest ``limit`` only.

    Catching up a missed day is still point-in-time (every input is fetched by date) and is marked ``late``.
    """
    ready = [d for d in sorted(sessions) if d >= start and now >= JAPAN.available_from(d)]
    return [d for d in ready[-limit:] if d not in recorded]


def write_day(root, data, ledger, raw):
    """Save the day's raw data and ranking, holding a lock for the day so every writer (the daily run or the CLI
    by hand) checks and writes in turn: a second writer cannot replace the raw file of a ranking just published."""
    raw_path = Path(data) / f"{ledger['date']}.json.gz"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    with open(raw_path.parent / f".{ledger['date']}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _write_day(root, data, ledger, raw)


def _write_day(root, data, ledger, raw):
    target = Path(root) / f"{ledger['date']}.json"
    raw_path = Path(data) / f"{ledger['date']}.json.gz"
    if target.exists():
        raise ValueError(f"{target} は記録済みです。固定した順位は上書きしません")
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, partial = tempfile.mkstemp(prefix=f".{raw_path.name}.", suffix=".tmp", dir=raw_path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as stream:
                stream.write(json.dumps(raw, ensure_ascii=False).encode())
            out.flush()
            os.fsync(out.fileno())  # the compressed bytes are on disk before the name points at them
        # The raw file first (it is git-ignored and no ranking points at it yet), then the ranking, once. A stop or
        # a failure in between leaves only a raw file, which the next run replaces; a ranking is never left
        # without its raw file. An existing ranking was refused above, so its raw file is never replaced.
        os.replace(partial, raw_path)
        sync_folder(raw_path.parent)
        publish(target, json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", exclusive=True)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)
    return target, raw_path


def read_raw(path):
    with gzip.open(path, "rb") as stream:
        return json.loads(stream.read())


def verify(root, data, day):
    """Check that the raw file matches the ledger hash and replays to every field the scoring reads: the date,
    status, eligible count, exclusions, the top candidates and every row."""
    ledger = json.loads((Path(root) / f"{day}.json").read_text(encoding="utf-8"))
    raw = read_raw(Path(data) / f"{day}.json.gz")
    if ledger.get("date") != str(day) or raw.get("date") != str(day) or digest(raw) != ledger["raw_sha256"]:
        return False
    result = replay(raw, ledger["rules"])
    plain = lambda value: json.loads(json.dumps(value, default=str))
    replayed = dict(status=result["status"], eligible=result.get("eligible", 0), excluded=result.get("excluded", {}),
                    top=[c["code"] for c in result.get("candidates", [])],
                    rows=ledger_rows(result) if result.get("scored") else {}, columns=list(COLUMNS))
    return all(plain(value) == ledger.get(key) for key, value in replayed.items())


def spearman(xs, ys):
    """Rank correlation of two equally long lists."""
    if len(xs) < 3:
        return None
    rx = percentile_ranks(dict(enumerate(xs)))
    ry = percentile_ranks(dict(enumerate(ys)))
    a, b = [rx[i] for i in range(len(xs))], [ry[i] for i in range(len(ys))]
    ma, mb = fmean(a), fmean(b)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    var = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
    return cov / var if var else None


def day_outcome(cache, sessions, index, horizon, ledger, benchmark, fee):
    score_at = ledger["columns"].index("score")
    pairs = [(row[score_at], r) for code, row in ledger["rows"].items()
             if (r := open_to_close(cache, sessions, index, horizon, code)) is not None]
    if not pairs:
        return None
    pairs.sort(key=lambda p: p[0])
    size = len(pairs) / QUANTILES
    quantiles = [fmean(r for _, r in pairs[round(q * size):round((q + 1) * size)]) for q in range(QUANTILES)]
    returns = {code: r for code in ledger["top"]
               if (r := open_to_close(cache, sessions, index, horizon, code)) is not None}
    bench = open_to_close(cache, sessions, index, horizon, benchmark)
    pct = lambda v: None if v is None else round(100 * (v - fee), 3)
    return dict(
        date=ledger["date"], horizon=horizon, end_date=str(sessions[index + horizon]), scored=len(pairs),
        missing=len(ledger["rows"]) - len(pairs), rank_ic=spearman(*zip(*pairs)),
        quantile_mean_pct=[round(100 * q, 3) for q in quantiles],
        top_pct=pct(fmean(returns.values())) if returns else None, top_missing=len(ledger["top"]) - len(returns),
        eligible_pct=pct(fmean(r for _, r in pairs)), topix_pct=pct(bench))


def topix_regime(source, days, end):
    """Per decision date, whether the TOPIX close is above its 200-session average (exit-rules-v1 condition G).

    ``None`` for every date when the index cannot be read (a source without ``records``, or an API error), and
    for a date with fewer than 200 earlier closes. The regime only labels the outcomes; it never changes them.
    """
    from .exit_rules import above_sma

    records = getattr(source, "records", None)
    if records is None or not days:
        return {}
    try:
        rows = list(records("/indices/bars/daily/topix", {"from": str(min(days) - timedelta(days=420)),
                                                          "to": str(end)}))
    except MarketDataError:
        return {}
    closes = sorted((date.fromisoformat(r["Date"]), float(r["C"])) for r in rows if r.get("C") is not None)
    return {day: above_sma([c for d, c in closes if d <= day]) for day in days}


def score(source, root, end, benchmark="13060", fee_bps=10):
    ledgers = {}
    for path in sorted(Path(root).glob("????-??-??.json")):
        ledger = json.loads(path.read_text(encoding="utf-8"))
        if date.fromisoformat(ledger["date"]) <= end and ledger["rows"]:
            ledgers[ledger["date"]] = ledger
    if not ledgers:
        raise ValueError("採点できる記録がありません")
    first = date.fromisoformat(min(ledgers))
    sessions = sessions_between(source, first, end)
    cache, rows = Snapshots(source), []
    fee = 2 * fee_bps / 10_000
    regimes = topix_regime(source, [date.fromisoformat(d) for d in ledgers], end)
    for day, ledger in ledgers.items():
        index = sessions.index(date.fromisoformat(day))
        for horizon in HORIZONS:
            if index + horizon >= len(sessions) or not cache.price(sessions[index + horizon]):
                continue
            outcome = day_outcome(cache, sessions, index, horizon, ledger, benchmark, fee)
            if outcome:
                outcome["rule_version"] = ledger["rule_version"]
                outcome["topix_above_sma200"] = regimes.get(date.fromisoformat(day))
                rows.append(outcome)
    return dict(ledger_version=LEDGER_VERSION, scored_through=str(end), **version_info(), fee_bps=fee_bps,
                benchmark=benchmark, days=len(ledgers), summary=summarize(rows), outcomes=rows)


def summarize(rows):
    summary = {}
    for version in sorted({r["rule_version"] for r in rows}):
        for horizon in HORIZONS:
            cells = [r for r in rows if r["rule_version"] == version and r["horizon"] == horizon]
            if not cells:
                continue
            ics = [r["rank_ic"] for r in cells if r["rank_ic"] is not None]
            gap = lambda key: [r["top_pct"] - r[key] for r in cells if r["top_pct"] is not None and r[key] is not None]
            summary.setdefault(version, {})[str(horizon)] = dict(
                days=len(cells), mean_rank_ic=round(fmean(ics), 4) if ics else None,
                positive_ic_days=f"{sum(v > 0 for v in ics)}/{len(ics)}",
                quantile_mean_pct=[round(fmean(r["quantile_mean_pct"][q] for r in cells), 3)
                                   for q in range(QUANTILES)],
                top_minus_eligible_pct=round(fmean(gap("eligible_pct")), 3) if gap("eligible_pct") else None,
                top_minus_topix_pct=round(fmean(gap("topix_pct")), 3) if gap("topix_pct") else None,
                top_beat_eligible=f"{sum(v > 0 for v in gap('eligible_pct'))}/{len(gap('eligible_pct'))}",
                top_beat_topix=f"{sum(v > 0 for v in gap('topix_pct'))}/{len(gap('topix_pct'))}",
                by_regime=by_regime(cells))
    return summary


def by_regime(cells):
    """The top's gap to TOPIX split by the TOPIX 200-session regime of the decision date (forward check of G)."""
    out = {}
    for label, flag in (("above_sma200", True), ("at_or_below_sma200", False)):
        part = [r for r in cells if r.get("topix_above_sma200") is flag
                and r["top_pct"] is not None and r["topix_pct"] is not None]
        if part:
            gaps = [r["top_pct"] - r["topix_pct"] for r in part]
            out[label] = dict(days=len(part), top_mean_pct=round(fmean(r["top_pct"] for r in part), 3),
                              top_minus_topix_pct=round(fmean(gaps), 3),
                              top_beat_topix=f"{sum(g > 0 for g in gaps)}/{len(gaps)}")
    return out
