"""The plan actually traded (screen v2 top 20, +10% / -8% / 20 sessions) as a mechanical rule (plan-test-v1).

Fixed in ``docs/analysis/plan-test/protocol.md`` before any result was computed. Every pick is bought at the open after
the judgment date and sold at the open after the first close at +10% or -8%, or after the 20th session. Each trade is
compared with the TOPIX ETF (1306) bought and sold at the same opens. The same plan on every eligible stock tells the
choice of stocks apart from the plan itself. ``history`` replays the unused years 2017-2022; ``forward`` scores the
rankings the daily run has frozen, without writing a new ledger of predictions.
"""

from datetime import date
from decimal import Decimal
import gzip
import json
from pathlib import Path
from statistics import fmean

from . import etf as etfmod
from . import swing_data
from .candidates import Snapshots, gather_forecasts, gather, screen_candidates, v2_rules
from .exit_rules import block_bootstrap, dividend_events_from_cache, leg
from .market import Issue, PriceSnapshot, Valuation

PROTOCOL = "plan-test-v1"
TARGET, STOP, MAX_SESSIONS = 0.10, -0.08, 20
LAST = MAX_SESSIONS + 1  # the session whose open ends every trade that met no condition
WAIT = 10  # sessions looked past LAST for an open when the issue did not trade
MARKETS = ("0101", "0111")  # First Section, then Prime from 2022-04
FIRST, LAST_EXIT, STEP = date(2017, 7, 3), date(2022, 6, 30), 5
HALTED = date(2020, 10, 1)  # the exchange was down all day: no prices
BLOCK, REPS = 8, 10_000
MIN_DATES, MIN_PICKS, MIN_GAIN, MIN_YEARS = 200, 10, 0.5, 4
FORWARD_FIRST, FORWARD_LAST, FORWARD_BLOCK = date(2026, 12, 14), date(2027, 11, 30), 40
VALUE_FIELDS = ("eps", "forward_eps", "per", "forward_per", "pbr", "roe", "forward_roe", "market_cap")


def exit_of(path, target=TARGET, stop=STOP, sessions=MAX_SESSIONS):
    """``(session, at, reason)`` of the sale; ``path[k]`` is ``(open, close)`` of session k (1 = purchase) or ``None``.

    ``at`` is "open", or "close" for a stock that stopped trading and is cashed out at its last close. ``None`` when
    the stock could not be bought or the prices end before the sale is known.
    """
    if len(path) < 2 or path[1] is None or not path[1][0]:
        return None
    entry, reason, decided = path[1][0], "time", sessions
    for k in range(1, min(sessions, len(path) - 1) + 1):
        close = path[k][1] if path[k] else None
        if close is None:
            continue
        change = close / entry - 1
        if change >= target - 1e-9 or change <= stop + 1e-9:
            reason, decided = ("target" if change > 0 else "stop"), k
            break
    for k in range(decided + 1, len(path)):
        if path[k] and path[k][0]:
            return k, "open", reason
    if len(path) <= sessions + 1:
        return None
    last = max(k for k in range(1, len(path)) if path[k] and path[k][1] is not None)
    return last, "close", "delisted"


def outcome(path, paid, bench, bench_paid, sold):
    """Net return in % of the stock and of the ETF over the same sessions for a sale from ``exit_of``."""
    k, at, _ = sold
    side = 0 if at == "open" else 1
    return (100 * (leg(path[1][0], path[k][side], paid(1, k)) - 1),
            100 * (leg(bench[1][0], bench[k][side], bench_paid(1, k)) - 1))


class Prices:
    """Adjusted open/close, raw close and turnover per session, for the issues of ``codes`` (``None`` for all)."""

    def __init__(self, cache_root, first=None, last=None, codes=None):
        self.sessions, bars, self.masters, _ = swing_data.load(cache_root, first, last)
        if codes is None:
            codes = {c for month in self.masters.values() for c, m in month.items() if m in MARKETS}
        keep = set(codes) | {etfmod.CODE}
        self.days = [{c: (b[0], b[3], b[6], b[5]) for c, b in rows.items() if c in keep and b} for _, rows in bars()]
        self.index = {d: n for n, d in enumerate(self.sessions)}
        self.etf_events = etfmod.ex_dates(etfmod.load_distributions(), self.sessions)
        self.dividends = {}

    def path(self, code, start):
        """``path[k]`` for k = 0..LAST+WAIT sessions after ``start``, cut where the data end."""
        return [self.days[n].get(code) for n in range(start, min(start + LAST + WAIT + 1, len(self.days)))]

    def paid(self, code, start):
        """Cash per adjusted share for a holder from session a's open to session b, as ``paid(a, b)``."""
        events = []
        for ex, amount in self.dividends.get(code, {}).items():
            n = self.index.get(ex)
            before = self.days[n - 1].get(code) if n else None
            if before and before[1] and before[2]:
                events.append((n - start, float(amount) * before[1] / before[2]))
        return lambda a, b: sum(cash for k, cash in events if a < k <= b)

    def etf_paid(self, start):
        return lambda a, b: float(etfmod.paid_between(self.etf_events, self.sessions[start + a],
                                                      self.sessions[start + b]))


def load_dividends(prices, fins_root, codes):
    """Fill ``prices.dividends`` for ``codes`` from the cached financial summaries of the loaded sessions."""
    rows = {}
    for day in prices.sessions:
        path = Path(fins_root) / f"{day}.json.gz"
        if not path.exists():
            continue
        with gzip.open(path, "rb") as stream:
            for r in json.loads(stream.read()):
                if r.get("Code") in codes:
                    rows.setdefault(r["Code"], []).append(r)
    prices.dividends, _ = dividend_events_from_cache(rows, prices.sessions)


def score_date(prices, start, picks, eligible):
    """One judgment date (session ``start``): the picks' trades and the same plan on every eligible stock."""
    bench, bench_paid = prices.path(etfmod.CODE, start), prices.etf_paid(start)

    def trade(code):
        path = prices.path(code, start)
        sold = exit_of(path)
        if sold is None:
            return None
        paid = prices.paid(code, start)
        mine, etf = outcome(path, paid, bench, bench_paid, sold)
        held = exit_of(path, target=float("inf"), stop=float("-inf"))
        hold, hold_etf = outcome(path, paid, bench, bench_paid, held)
        return dict(code=code, sold_session=sold[0], reason=sold[2], pct=round(mine, 4), etf_pct=round(etf, 4),
                    hold_pct=round(hold, 4), hold_etf_pct=round(hold_etf, 4))

    trades = [t for c in picks if (t := trade(c)) is not None]
    everyone = [t for c in eligible if (t := trade(c)) is not None]
    if not trades or not everyone:
        return None
    gap = lambda ts, a="pct", b="etf_pct": fmean(t[a] - t[b] for t in ts)
    return dict(date=str(prices.sessions[start]), picks=len(picks), not_bought=len(picks) - len(trades),
                eligible=len(everyone), plan_pct=round(fmean(t["pct"] for t in trades), 4),
                etf_pct=round(fmean(t["etf_pct"] for t in trades), 4), excess_pt=round(gap(trades), 4),
                eligible_excess_pt=round(gap(everyone), 4), selection_pt=round(gap(trades) - gap(everyone), 4),
                hold_excess_pt=round(gap(trades, "hold_pct", "hold_etf_pct"), 4), trades=trades)


def describe(trades):
    wins = [t["pct"] for t in trades if t["pct"] > 0]
    losses = [t["pct"] for t in trades if t["pct"] <= 0]
    mean = lambda xs: round(fmean(xs), 2) if xs else None
    share = lambda n: round(100 * n / len(trades), 1)
    return dict(trades=len(trades), win_rate=share(len(wins)), avg_win_pct=mean(wins), avg_loss_pct=mean(losses),
                mean_pct=mean([t["pct"] for t in trades]), worst_pct=round(min(t["pct"] for t in trades), 2),
                etf_mean_pct=mean([t["etf_pct"] for t in trades]),
                etf_win_rate=share(sum(t["etf_pct"] > 0 for t in trades)),
                beat_etf_rate=share(sum(t["pct"] > t["etf_pct"] for t in trades)),
                mean_sessions=round(fmean(t["sold_session"] - 1 for t in trades), 1),
                exits={r: share(sum(t["reason"] == r for t in trades)) for r in ("target", "stop", "time", "delisted")})


def summarize(rows, block):
    """Means over judgment dates with their block-bootstrap 5% and 95% points. No verdict."""
    if not rows:
        return dict(dates=0)
    out = dict(dates=len(rows), **describe([t for r in rows for t in r["trades"]]),
               not_bought=sum(r["not_bought"] for r in rows), picks_per_date=round(fmean(r["picks"] for r in rows), 1))
    for name in ("plan_pct", "excess_pt", "eligible_excess_pt", "selection_pt", "hold_excess_pt"):
        values = [r[name] for r in rows]
        cell = dict(mean=round(fmean(values), 3), positive_dates=f"{sum(v > 0 for v in values)}/{len(values)}")
        if len(values) >= 2 * block:
            cell.update(lower_5pct=round(block_bootstrap(values, block, REPS, 0, 0.05), 3),
                        upper_95pct=round(block_bootstrap(values, block, REPS, 0, 0.95), 3))
        out[name] = cell
    years = sorted({r["date"][:4] for r in rows})
    out["by_year"] = {y: dict(dates=len(part), plan_pct=round(fmean(r["plan_pct"] for r in part), 3),
                              excess_pt=round(fmean(r["excess_pt"] for r in part), 3),
                              selection_pt=round(fmean(r["selection_pt"] for r in part), 3))
                      for y in years if (part := [r for r in rows if r["date"].startswith(y)])}
    return out


def history_verdict(summary):
    """The protocol's part A decision."""
    if summary["dates"] < MIN_DATES or summary["picks_per_date"] < MIN_PICKS:
        return dict(status="評価不能", adopted=False)
    excess = summary["excess_pt"]
    checks = dict(mean_at_least=excess["mean"] >= MIN_GAIN, lower_above_zero=excess["lower_5pct"] > 0,
                  selection_positive=summary["selection_pt"]["mean"] > 0,
                  years_positive=sum(y["excess_pt"] > 0 for y in summary["by_year"].values()) >= MIN_YEARS)
    status = "採用" if all(checks.values()) else "ETF に負ける" if excess["upper_95pct"] < 0 else "差を確認できない"
    return dict(status=status, adopted=all(checks.values()), checks=checks)


class CachedSource:
    """The screen's inputs: prices and summaries from the local caches, issue lists and valuations saved on first use."""

    def __init__(self, prices, api, fins_root, store):
        self.prices, self.api, self.fins, self.store = prices, api, Path(fins_root), Path(store)

    def price_snapshot(self, day):
        number = lambda v: None if v is None else Decimal(repr(v))
        return {c: PriceSnapshot(number(b[2]), number(b[1]), number(b[3]), number(b[0]))
                for c, b in self.prices.days[self.prices.index[day]].items()}

    def _saved(self, kind, day, fetch):
        path = self.store / kind / f"{day}.json.gz"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".tmp")
            with gzip.open(part, "wt", encoding="utf-8") as stream:
                json.dump(fetch(), stream, ensure_ascii=False)
            part.replace(path)
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)

    def issues(self, day):
        rows = self._saved("issues", day, lambda: {c: [i.name, i.in_scope, i.sector, i.market, i.common_stock]
                                                   for c, i in self.api.issues(day).items()})
        return {c: Issue(*v) for c, v in rows.items()}

    def valuations(self, day):
        text = lambda v: None if v is None else str(v)
        rows = self._saved("valuations", day, lambda: {c: [text(getattr(v, f)) for f in VALUE_FIELDS]
                                                       for c, v in self.api.valuations(day).items()})
        return {c: Valuation(*(None if x is None else Decimal(x) for x in v)) for c, v in rows.items()}

    def profit_forecasts(self, day):
        from .jquants import JQuantsMarketData

        with gzip.open(self.fins / f"{day}.json.gz", "rb") as stream:
            rows = json.loads(stream.read())
        return [f for r in rows if r.get("DiscDate") == str(day) for f in JQuantsMarketData.forecasts_from_row(r, day)]


def judgment_indices(sessions, first=FIRST, last_exit=LAST_EXIT, step=STEP):
    start = next(n for n, d in enumerate(sessions) if d >= first)
    return [n for n in range(start, len(sessions) - LAST, step) if sessions[n + LAST] <= last_exit]


def history(api, cache_root, fins_root, store="data/plan-test", log=print):
    """Part A: the unused years. Prices past the last exit are loaded only for issues whose sale day had no open."""
    prices = Prices(cache_root, last=date(2022, 7, 29))
    cache, rules = Snapshots(CachedSource(prices, api, fins_root, store)), v2_rules(markets=MARKETS)
    screens, skipped = [], []
    for n in judgment_indices(prices.sessions):
        issues, snapshots, valuations, _ = gather(cache, prices.sessions, n, rules)
        result = screen_candidates(prices.sessions[n], issues, snapshots, valuations, rules,
                                   gather_forecasts(cache, prices.sessions, n))
        if result["status"] != "completed":
            # Only the day the exchange was down (2020-10-01) and the days that look back to it may be left out.
            if not any(k <= n and prices.sessions[n - k] == HALTED for k in (0, *rules.lookbacks)):
                raise ValueError(f"{prices.sessions[n]}: スクリーニングを計算できません（{result.get('reason')}）")
            skipped.append(str(prices.sessions[n]))
            continue
        screens.append((n, [c["code"] for c in result["candidates"]], result["eligible_codes"]))
        if len(screens) % 25 == 0:
            log(f"{prices.sessions[n]} まで（{len(screens)}判断日）")
    load_dividends(prices, fins_root, {c for _, _, codes in screens for c in codes})
    rows = [r for n, picks, codes in screens if (r := score_date(prices, n, picks, codes)) is not None]
    summary = summarize(rows, BLOCK)
    return dict(protocol=PROTOCOL, part="A", rules=rules.to_json(), summary=summary, verdict=history_verdict(summary),
                skipped=skipped, rows=rows)


def forward_verdict(summary, finished):
    if not finished:
        return f"途中経過（判定は {FORWARD_LAST} までの判断の取引がすべて終わった後の1回だけ）"
    excess = summary["excess_pt"]
    return "支持" if excess["lower_5pct"] > 0 else "否定" if excess["upper_95pct"] < 0 else "差を確認できない"


def forward(root, data, cache_root, fins_root):
    """Part B: score the frozen rankings whose trades must all have ended.

    A day is scored only when its 21st session is in the cache: counting trades that met a condition early before the
    rest have ended would favour quick exits. A day whose v2 ranking cannot be rebuilt yet is listed, not skipped.
    """
    from .screen_ledger import cached_forecasts, read_raw, rebuild

    days = sorted(date.fromisoformat(p.stem) for p in Path(root).glob("????-??-??.json"))
    prices = Prices(cache_root, first=days[0] if days else None)
    all_sessions = [date.fromisoformat(d) for d in json.loads((Path(cache_root) / "sessions.json").read_text())]
    screens, waiting, not_rebuilt = [], [], []
    for day in days:
        n = prices.index.get(day)
        if n is None or n + LAST >= len(prices.sessions):
            waiting.append(str(day))
            continue
        raw = Path(data) / f"{day}.json.gz"
        forecasts = cached_forecasts(fins_root, all_sessions, day)
        if not raw.exists() or forecasts is None:
            not_rebuilt.append(str(day))
            continue
        ledger = json.loads((Path(root) / f"{day}.json").read_text(encoding="utf-8"))
        result = rebuild(read_raw(raw), ledger["rules"], forecasts)
        if result["status"] != "completed":
            not_rebuilt.append(str(day))
            continue
        screens.append((n, [c["code"] for c in result["candidates"]], result["eligible_codes"]))
    load_dividends(prices, fins_root, {c for _, _, codes in screens for c in codes})
    rows = [r for n, picks, codes in screens if (r := score_date(prices, n, picks, codes)) is not None]
    formal = [r for r in rows if FORWARD_FIRST <= date.fromisoformat(r["date"]) <= FORWARD_LAST]
    reference = [r for r in rows if date.fromisoformat(r["date"]) < FORWARD_FIRST]
    due = [d for d in (*waiting, *not_rebuilt) if FORWARD_FIRST <= date.fromisoformat(d) <= FORWARD_LAST]
    finished = bool(formal) and not due and prices.sessions[-1] > FORWARD_LAST
    summary = summarize(formal, FORWARD_BLOCK)
    return dict(protocol=PROTOCOL, part="B", prices_through=str(prices.sessions[-1]) if prices.sessions else None,
                status=forward_verdict(summary, finished), summary=summary,
                reference=summarize(reference, FORWARD_BLOCK), waiting=waiting, not_rebuilt=not_rebuilt, rows=rows)
