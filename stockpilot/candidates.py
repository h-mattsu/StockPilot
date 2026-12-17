"""Medium-term candidate screen over TSE Prime (Standard and Growth on request).

The fast ``scan`` finds one-day movers. This screen ranks every Prime common stock that a small account can
actually buy, on four factors fixed before any result was seen (equal weights, cross-sectional percentile ranks):

- momentum: split-adjusted return from 120 to 5 sessions ago (the last week is skipped to avoid short reversals)
- revision: change of the company-forecast EPS over the last 60 sessions
- value: forward earnings yield (1 / forward PER)
- quality: forward ROE

It only uses two bulk endpoints per date (daily bars and daily valuation), so a full screen costs a handful of
API calls and the same code can be replayed on past dates.

v2 (``one_off_net_ratio`` set) also reads the financial summaries disclosed in the last 200 days. When a company's
forecast net income exceeds its forecast ordinary profit (operating profit without one), the excess is treated as a
one-off gain: value and quality are scaled as if net income were ``ratio`` times that core profit
(docs/analysis/candidate-screen/protocol-v2.md).
"""

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from statistics import fmean, median

from .market import Issue, PriceSnapshot, Valuation

D = Decimal
RULE_VERSION = "candidate-screen-v1"
RULE_V2 = "candidate-screen-v2"
FORECAST_DAYS = 200  # financial summaries older than this are not read
MARKETS = {"prime": "0111", "standard": "0112", "growth": "0113"}
FACTORS = ("momentum", "revision", "value", "quality")
LOT = 100  # TSE trading unit for every listed common stock since 2018


@dataclass(frozen=True)
class ScreenRules:
    min_turnover_yen: Decimal = D("500000000")
    max_lot_cost_yen: Decimal | None = D("900000")
    momentum_from: int = 120
    momentum_skip: int = 5
    revision_lookback: int = 60
    max_per_sector: int = 2
    top: int = 20
    markets: tuple | None = None  # J-Quants market codes; None keeps the v1 universe (TSE Prime)
    weights: dict = field(default_factory=lambda: dict.fromkeys(FACTORS, 1))
    one_off_net_ratio: float | None = None  # v2: net income kept per yen of core profit; None keeps v1

    @property
    def version(self):
        return RULE_VERSION if self.one_off_net_ratio is None else RULE_V2

    @property
    def lookbacks(self):
        """Sessions before the screen date that need a price snapshot."""
        return sorted({self.momentum_skip, 20, 60, self.momentum_from})

    def to_json(self):
        saved = {k: (str(v) if isinstance(v, D) else v) for k, v in asdict(self).items()}
        if self.one_off_net_ratio is None:
            del saved["one_off_net_ratio"]  # v1 ledgers predate the option
        if self.markets is None:
            del saved["markets"]  # v1 ledgers predate the option; keep their rules unchanged
        else:
            saved["markets"] = list(self.markets)
        return saved

    def covers(self, issue):
        if self.markets is None:
            return issue.in_scope
        return issue.common_stock and issue.market in self.markets


def ratio(now, before):
    if now is None or before is None or now <= 0 or before <= 0:
        return None
    return float(now / before - 1)


def percentile_ranks(values):
    """Rank in [0, 1] with ties averaged; missing values are left out."""
    present = sorted((v, c) for c, v in values.items() if v is not None)
    if len(present) < 2:
        return {c: 0.5 for _, c in present}
    ranks, i = {}, 0
    while i < len(present):
        j = i
        while j + 1 < len(present) and present[j + 1][0] == present[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[present[k][1]] = ((i + j) / 2) / (len(present) - 1)
        i = j + 1
    return ranks


def current_forecasts(day, forecasts):
    """Each company's latest forecast for its current fiscal year as of ``day``.

    The current year is the earliest one ending on or after ``day``; without one (results of a year that just ended
    are not out yet), the latest year that has ended. Only forecasts with a net income are used.
    """
    latest = {}
    for item in sorted(forecasts, key=lambda f: f.order):
        if item.net_income is not None and item.disclosed_on <= day:
            latest[(item.code, item.fiscal_end)] = item
    by_code = {}
    for (code, _), item in latest.items():
        by_code.setdefault(code, []).append(item)
    chosen = {}
    for code, items in by_code.items():
        ahead = [f for f in items if f.fiscal_end >= day]
        chosen[code] = min(ahead, key=lambda f: f.fiscal_end) if ahead else max(items, key=lambda f: f.fiscal_end)
    return chosen


def one_off(forecast, ratio):
    """Scale factor for value and quality when forecast net income exceeds core profit, else ``None``."""
    if forecast is None:
        return None
    core = forecast.ordinary_profit if forecast.ordinary_profit is not None else forecast.operating_profit
    net = forecast.net_income
    if core is None or net is None or net <= max(core, 0):
        return None
    kept = max(core, 0) * D(str(ratio))
    return dict(disclosed_on=str(forecast.disclosed_on), fiscal_end=str(forecast.fiscal_end),
                core_profit=float(core), core_kind="ordinary" if forecast.ordinary_profit is not None else "operating",
                net_income=float(net), factor=round(float(kept / net), 6))


def screen_candidates(day, issues, snapshots, valuations, rules=ScreenRules(), forecasts=None):
    """Rank buyable Prime stocks on ``day``.

    ``snapshots`` maps a lookback (0 = ``day``) to that session's ``{code: PriceSnapshot}``.
    ``valuations`` maps 0 and ``rules.revision_lookback`` to ``{code: Valuation}``.
    ``forecasts`` (v2 only) lists the ``ProfitForecast`` disclosed in the last ``FORECAST_DAYS`` days.
    """
    if rules.one_off_net_ratio is not None and forecasts is None:
        raise ValueError("v2 のスクリーニングには決算サマリーの予想が必要です")
    current = current_forecasts(day, forecasts) if forecasts is not None else {}
    today, values = snapshots[0], valuations[0]
    if not today or not values:
        return dict(status="insufficient_data", as_of=str(day), rule_version=rules.version,
                    reason="当日の日足またはバリュエーションが空です")
    excluded, dropped, rows = {}, {}, {}

    def drop(code, reason):
        excluded[reason] = excluded.get(reason, 0) + 1
        dropped[code] = reason

    for code, issue in issues.items():
        if not rules.covers(issue):
            continue
        bar = today.get(code)
        if bar is None or not bar.close or not bar.adjusted_close:
            drop(code, "当日の株価なし")
            continue
        past = {k: snapshots[k].get(code) for k in rules.lookbacks}
        if any(s is None or not s.adjusted_close for s in past.values()):
            drop(code, "価格履歴不足")
            continue
        turnovers = [s.turnover for s in (snapshots.get(k, {}).get(code) for k in (0, 5, 20, 60))
                     if s is not None and s.turnover is not None]
        if len(turnovers) < 3 or median(turnovers) < rules.min_turnover_yen:
            drop(code, "売買代金不足")
            continue
        lot_cost = bar.close * LOT
        if rules.max_lot_cost_yen is not None and lot_cost > rules.max_lot_cost_yen:
            drop(code, "1単元が予算超過")
            continue
        value = values.get(code)
        if value is None or value.forward_per is None or value.forward_per <= 0:
            drop(code, "会社予想ベースの利益なし")
            continue
        old = valuations.get(rules.revision_lookback, {}).get(code)
        adjust = one_off(current.get(code), rules.one_off_net_ratio) if rules.one_off_net_ratio is not None else None
        factor = adjust["factor"] if adjust else 1.0
        rows[code] = dict(
            code=code, name=issue.name, sector=issue.sector, close=float(bar.close), lot_cost_yen=float(lot_cost),
            turnover_median_yen=float(median(turnovers)),
            market_cap_million_yen=float(value.market_cap) if value.market_cap is not None else None,
            forward_per=float(value.forward_per), pbr=float(value.pbr) if value.pbr is not None else None,
            forward_roe=float(value.forward_roe) if value.forward_roe is not None else None,
            returns_pct={str(k): round(100 * ratio(bar.adjusted_close, s.adjusted_close), 2)
                         for k, s in past.items()},
            raw=dict(
                momentum=ratio(past[rules.momentum_skip].adjusted_close, past[rules.momentum_from].adjusted_close),
                revision=ratio(value.forward_eps, old.forward_eps if old else None),
                value=float(1 / value.forward_per) * factor,
                quality=float(value.forward_roe) * factor if value.forward_roe is not None else None))
        if adjust:
            rows[code]["one_off"] = adjust
    if not rows:
        return dict(status="no_candidates", as_of=str(day), rule_version=rules.version, rules=rules.to_json(),
                    eligible=0, excluded=excluded, candidates=[])
    ranks = {f: percentile_ranks({c: r["raw"][f] for c, r in rows.items()}) for f in FACTORS}
    total = sum(rules.weights.values())
    for code, row in rows.items():
        row["ranks"] = {f: round(ranks[f].get(code, 0.5), 4) for f in FACTORS}
        row["missing"] = [f for f in FACTORS if row["raw"][f] is None]
        row["score"] = round(sum(rules.weights[f] * row["ranks"][f] for f in FACTORS) / total, 4)
    ordered = sorted(rows.values(), key=lambda r: (-r["score"], r["code"]))
    for place, row in enumerate(ordered, 1):
        row["place"] = place
    picked = pick(ordered, rules)
    extra = {}
    if rules.one_off_net_ratio is not None:
        extra["one_off_adjusted"] = sorted(c for c, r in rows.items() if "one_off" in r)
        extra["forecast_coverage"] = sum(c in current for c in rows)
    return dict(status="completed", as_of=str(day), rule_version=rules.version, rules=rules.to_json(),
                eligible=len(rows), excluded=excluded, candidates=picked, **extra,
                eligible_codes=sorted(rows), scored=rows, dropped=dropped)


def pick(ordered, rules, skip=frozenset()):
    """The first ``rules.top`` rows in ``ordered``, at most ``rules.max_per_sector`` a sector, leaving out ``skip``."""
    picked, per_sector = [], {}
    for row in ordered:
        if len(picked) >= rules.top:
            break
        if row["code"] in skip or per_sector.get(row["sector"], 0) >= rules.max_per_sector:
            continue
        per_sector[row["sector"]] = per_sector.get(row["sector"], 0) + 1
        picked.append(row)
    return picked


def lookup(result, codes):
    """Where each requested code landed: its row in the full ranking, or why it was left out."""
    scored, dropped, found = result.get("scored", {}), result.get("dropped", {}), {}
    for code in codes:
        key = code if code in scored or code in dropped else f"{code}0"
        if key in scored:
            found[code] = dict(scored[key], of=result["eligible"])
        else:
            found[code] = dict(code=key, excluded=dropped.get(key, "対象市場の普通株にない（J-Quants 未収録を含む）"))
    return found


def sessions_between(source, start, end):
    calendar = source.calendar(start, end)
    return sorted(d for d, trading in calendar.items() if trading)


class Snapshots:
    """Per-date cache so overlapping lookbacks are fetched once."""

    def __init__(self, source):
        self.source, self.prices, self.values, self.masters, self.forecasts = source, {}, {}, {}, {}

    def price(self, day):
        if day not in self.prices:
            self.prices[day] = self.source.price_snapshot(day)
        return self.prices[day]

    def valuation(self, day):
        if day not in self.values:
            self.values[day] = self.source.valuations(day)
        return self.values[day]

    def forecast(self, day):
        if day not in self.forecasts:
            self.forecasts[day] = self.source.profit_forecasts(day)
        return self.forecasts[day]

    def master(self, day):
        if day not in self.masters:
            self.masters[day] = self.source.issues(day)
        return self.masters[day]


def gather(cache, sessions, index, rules):
    """Every input the screen reads on ``sessions[index]``: issues, price snapshots and valuations."""
    day = sessions[index]
    need = max(rules.momentum_from, rules.revision_lookback)
    if index < need:
        raise ValueError(f"{day} の {need} 営業日前のデータが範囲外です")
    snapshots = {0: cache.price(day)}
    for k in {*rules.lookbacks, 5, 20, 60}:
        snapshots[k] = cache.price(sessions[index - k])
    valuations = {0: cache.valuation(day),
                  rules.revision_lookback: cache.valuation(sessions[index - rules.revision_lookback])}
    dates = {k: str(sessions[index - k]) for k in snapshots}
    return cache.master(day), snapshots, valuations, dates


def gather_forecasts(cache, sessions, index):
    """Profit forecasts disclosed on the sessions in the ``FORECAST_DAYS`` days up to ``sessions[index]``."""
    day = sessions[index]
    since = day - timedelta(days=FORECAST_DAYS)
    if sessions[0] > since:
        raise ValueError(f"{day} の {FORECAST_DAYS} 日前からの営業日が範囲外です")
    return [f for d in sessions[:index + 1] if d > since for f in cache.forecast(d)]


def screen_on(cache, sessions, index, rules):
    issues, snapshots, valuations, _ = gather(cache, sessions, index, rules)
    forecasts = gather_forecasts(cache, sessions, index) if rules.one_off_net_ratio is not None else None
    return screen_candidates(sessions[index], issues, snapshots, valuations, rules, forecasts)


def recent_sessions(source, day):
    return sessions_between(source, day - timedelta(days=260), day)


def v2_rules(**overrides):
    return ScreenRules(one_off_net_ratio=0.7, **overrides)


def run_screen(source, day, rules=ScreenRules()):
    sessions = recent_sessions(source, day)
    if not sessions or sessions[-1] != day:
        return dict(status="market_closed", as_of=str(day), rule_version=rules.version)
    return screen_on(Snapshots(source), sessions, len(sessions) - 1, rules)


def open_to_close(cache, sessions, index, horizon, code):
    """Next-open to horizon-close return, same convention as ``quantitative.forward_return``."""
    if index + horizon >= len(sessions):
        return None
    entry = cache.price(sessions[index + 1]).get(code)
    exit_ = cache.price(sessions[index + horizon]).get(code)
    if entry is None or exit_ is None:
        return None
    return ratio(exit_.adjusted_close, entry.adjusted_open)


def backtest(source, start, end, rules=ScreenRules(), step=20, horizons=(20, 60), benchmark="13060",
             fee_bps=10, cache=None):
    """Screen every ``step`` sessions and compare the picks with the eligible universe and TOPIX.

    Each portfolio is equal-weight, bought at the next open and valued at the horizon close, with a round-trip
    fee. A stock without an exit price (delisted, suspended) is counted and left out of both averages.
    """
    need = max(rules.momentum_from, rules.revision_lookback)
    back = max(int(need * 1.6) + 20, FORECAST_DAYS + 10 if rules.one_off_net_ratio is not None else 0)
    sessions = sessions_between(source, start - timedelta(days=back),
                                end + timedelta(days=int(max(horizons) * 1.6) + 20))
    first = next(i for i, d in enumerate(sessions) if d >= start)
    if first < need:
        raise ValueError(f"開始日 {start} の {need} 営業日前のデータが取得範囲外です")
    cache, rows = cache or Snapshots(source), []
    fee = 2 * fee_bps / 10_000
    index = first
    while index < len(sessions) and sessions[index] <= end:
        if index + max(horizons) >= len(sessions):
            break
        result = screen_on(cache, sessions, index, rules)
        if result["status"] == "completed":
            picks = [c["code"] for c in result["candidates"]]
            row = dict(date=str(sessions[index]), eligible=result["eligible"], picks=picks)
            if "one_off_adjusted" in result:
                row["one_off_adjusted"] = len(result["one_off_adjusted"])
                row["one_off_picked"] = [c["code"] for c in result["candidates"] if "one_off" in c]
            for h in horizons:
                pick_r = [r for c in picks if (r := open_to_close(cache, sessions, index, h, c)) is not None]
                all_r = [r for c in result["eligible_codes"]
                         if (r := open_to_close(cache, sessions, index, h, c)) is not None]
                bench = open_to_close(cache, sessions, index, h, benchmark)
                row[str(h)] = dict(
                    picks_pct=round(100 * (fmean(pick_r) - fee), 3) if pick_r else None,
                    eligible_pct=round(100 * (fmean(all_r) - fee), 3) if all_r else None,
                    topix_pct=round(100 * (bench - fee), 3) if bench is not None else None,
                    missing_exit=len(picks) - len(pick_r))
            rows.append(row)
        index += step
    return dict(rule_version=rules.version, rules=rules.to_json(), step_sessions=step, fee_bps=fee_bps,
                benchmark=benchmark, dates=len(rows), summary=summarize(rows, horizons), rows=rows)


def summarize(rows, horizons):
    summary = {}
    for h in horizons:
        cells = [r[str(h)] for r in rows if r[str(h)]["picks_pct"] is not None]
        if not cells:
            continue
        def avg(key):
            vals = [c[key] for c in cells if c[key] is not None]
            return round(fmean(vals), 3) if vals else None
        vs = lambda key: [c["picks_pct"] - c[key] for c in cells if c[key] is not None]
        summary[str(h)] = dict(
            count=len(cells), picks_mean_pct=avg("picks_pct"), eligible_mean_pct=avg("eligible_pct"),
            topix_mean_pct=avg("topix_pct"),
            beat_eligible=f"{sum(d > 0 for d in vs('eligible_pct'))}/{len(vs('eligible_pct'))}",
            beat_topix=f"{sum(d > 0 for d in vs('topix_pct'))}/{len(vs('topix_pct'))}",
            note="窓が重なる（step < horizon）場合、回数は独立な試行数ではない")
    return summary
