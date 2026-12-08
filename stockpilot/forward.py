"""Forward (prospective) daily decision ledger.

Each trading day is frozen in ``<root>/ledger/<date>/``:

- ``input.json``: the quantitative input built after the 17:00 JST data cut, with its config and hash.
- ``context.json``: scheduled market events (BOJ, FOMC, US/Japan CPI, payrolls, SQ) and each issue's estimated
  results date, counted in Tokyo sessions. Built by the program after ``input.json``.
- ``news.json`` (optional): market, sector and company news an AI agent gathered after the close, with source,
  publication and fetch times and its own short summary. Checked and hashed at ``commit``.
- ``ai.json`` (optional): an AI agent's qualitative views on that exact input, written before the next open.
  Evidence ids may cite the input, ``news:<id>`` and ``event:<id>``.
- ``decision.json``: target shares for every strategy, executed at the next session's open.

Positions and cash are never stored as mutable state. They are rebuilt from the frozen decisions and
market data on every run, so a rerun of the same day gives the same answer.
"""

from copy import deepcopy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
from statistics import fmean
from urllib.parse import urlsplit

from .backtest import Account, dividend_events, lots, metrics, strategy_targets
from .history import attach_qualitative, quotes as daily_quotes
from .market import JAPAN, MarketDataError
from .quantitative import HORIZONS, RULE_VERSION, dated_inputs, digest, forward_return
from .review import version_info

D = Decimal
STRATEGIES = ("buy_and_hold", "topix_etf", "quantitative", "ai_assisted")
VIEWS = ("allow", "watch", "avoid")
# From this decision day on, news.json and ai.json are written only by the unattended daily run (journal 2026-12-04).
AUTOMATED_FROM = date(2026, 12, 4)
SESSION_OPEN = time(9)
LEDGER_VERSION = "forward-ledger-v1"


def ledger_version(config):
    """A ledger root may declare its own version in config.json (forward-ledger-v2 runs beside v1)."""
    return (config or {}).get("ledger_version", LEDGER_VERSION)


def stable(value):
    """The JSON form that is written to disk, so hashes survive a round trip."""
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, default=str, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def day_config(base, materials, day):
    """Concrete config for one decision day: rolling calibration that ends before the day."""
    years = int(base["calibration_years"])
    start = day.replace(year=day.year - years)
    config = {k: v for k, v in base.items() if k != "calibration_years"}
    config.update(calibration_start=str(start), calibration_end=str(day - timedelta(days=1)),
                  as_of_universe=str(start), validation_windows=[[str(day), str(day)]],
                  qualitative={code: materials.get(code, {"code": code, "items": []})
                               for code in base["universe"]})
    return config


def build_input(sessions, prices, config, day, disclosures=None, supply=None, ahead=None):
    inputs = dated_inputs(sessions, prices, config, disclosures, supply, ahead=ahead)
    attach_qualitative(inputs, config)
    return stable(inputs[str(day)])


def supply_rows(source, config, day):
    """Margin balances, short selling and investor flows per issue when the config asks for them (Standard plan).

    The sector for the sector short-selling ratio comes from the issue list of the decision day itself, a session,
    so the lookup never reads a later list. The rows are summarised at the 17:00 cut in ``dated_inputs``."""
    if not config.get("supply_demand"):
        return None
    from .supply import fetch_all

    master = source.issues(day)
    start = date.fromisoformat(config["calibration_start"])
    return {code: fetch_all(source, code, getattr(master.get(code), "sector", None), start, day)
            for code in sorted(config["universe"])}


def prepare(source, base, materials, day, now):
    from .history import disclosure_dataset, market_dataset

    if now < JAPAN.available_from(day):
        raise ValueError("日足の配信目安（17時）以降に実行してください")
    config = day_config(base, materials, day)
    calendar = source.calendar(day, day)
    if not calendar.get(day):
        raise ValueError(f"{day} は取引日ではありません")
    sessions, prices = market_dataset(source, config, day)
    if sessions[-1] != day or any(day not in prices[c] for c in config["universe"]):
        raise ValueError(f"{day} の日足がまだ揃っていません")
    # The exchange calendar is published about a year ahead, so reading it does not look ahead.
    ahead = sorted(d for d, trading in source.calendar(day, day + timedelta(days=400)).items() if trading)
    item = build_input(sessions, prices, config, day, disclosure_dataset(source, config),
                       supply_rows(source, config, day), ahead)
    return dict(ledger_version=ledger_version(config), date=str(day), prepared_at=now.isoformat(),
                **version_info(), config=config, config_sha256=digest(config),
                input=item, input_sha256=digest(item))


def evidence_exists(row, ref, context=None, news=None):
    """An evidence id is a qualitative material id, ``news:<id>``, ``event:<id>`` or an input path such as
    ``input:metrics.momentum20_pct``."""
    if ref in row.get("qualitative", {}):
        return True
    if ref.startswith("news:"):
        return any(item["id"] == ref[5:] for item in (news or {}).get("items", []))
    if ref.startswith("event:"):
        return any(event["id"] == ref[6:] for event in (context or {}).get("calendar", {}).get("events", []))
    if not ref.startswith("input:"):
        return False
    node = row
    for part in ref[len("input:"):].split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def validate_ai(prepared, ai, context=None, news=None):
    if ai["input_sha256"] != prepared["input_sha256"] or not str(ai.get("author", "")).strip():
        raise ValueError("AI判断の input_sha256 または author が入力と一致しません")
    symbols = prepared["input"]["symbols"]
    if set(ai["issues"]) != set(symbols):
        raise ValueError("AI判断は全対象銘柄分が必要です")
    for code, row in ai["issues"].items():
        if row["view"] not in VIEWS or not row["reason"].strip():
            raise ValueError(f"{code}: view または reason が不正です")
        refs = row.get("evidence_ids", [])
        if row["view"] != "watch" and not refs:
            raise ValueError(f"{code}: allow / avoid には根拠IDが必要です")
        missing = [ref for ref in refs if not evidence_exists(symbols[code], ref, context, news)]
        if missing:
            raise ValueError(f"{code}: 入力にない根拠IDです: {missing}")
        for horizon, value in row.get("forecast_pct", {}).items():
            if int(horizon) not in HORIZONS or not isinstance(value, (int, float)):
                raise ValueError(f"{code}: forecast_pct は {HORIZONS} 営業日の数値で指定してください")


NEWS_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
TEXT_LIMIT = 400  # summaries are the agent's own words; article text is not copied into the ledger


def stamp(value, label):
    when = datetime.fromisoformat(value) if "T" in value else datetime.combine(
        date.fromisoformat(value), time.min, JAPAN.timezone)
    if when.utcoffset() is None:
        raise ValueError(f"{label} にはタイムゾーンが必要です")
    return when


def context(source, prepared, day, now, events_path=None):
    """The program-built event calendar for one decision day."""
    from . import market_calendar

    data = market_calendar.load(events_path or market_calendar.DEFAULT_EVENTS)
    ahead = source.calendar(day, day + timedelta(days=60))
    sessions = sorted(d for d, trading in ahead.items() if trading)
    try:  # free on every plan; covers companies with March or September year ends
        announced = market_calendar.announced_results(source.records("/equities/earnings-calendar", {}), day)
        calendar_note = dict(source="J-Quants /equities/earnings-calendar", fetched_at=now.isoformat(),
                             issues=len(announced))
    except MarketDataError as err:
        announced, calendar_note = {}, dict(source="J-Quants /equities/earnings-calendar", error=str(err))
    return dict(ledger_version=ledger_version(prepared["config"]), date=str(day), prepared_at=now.isoformat(),
                **version_info(), input_sha256=prepared["input_sha256"], events_checked_at=data.get("checked_at"),
                events_sha256=digest(data), calendar=market_calendar.upcoming(day, sessions, data),
                earnings=market_calendar.earnings(prepared["input"], sessions, announced=announced),
                earnings_calendar=calendar_note)


def validate_news(news, prepared, deadline, now):
    """News an agent gathered between the close and the next open: dated, sourced and summarised."""
    day = prepared["date"]
    close = datetime.combine(date.fromisoformat(day), time(15, 30), JAPAN.timezone)
    if news.get("date") != day or not str(news.get("author", "")).strip():
        raise ValueError("news.json の date または author が不正です")
    searches = news.get("searches")
    if not isinstance(searches, list) or not searches:
        raise ValueError("news.json には調べた範囲（searches）が必要です。見つからなかった場合も記録します")
    universe = set(prepared["input"]["symbols"])
    for row in searches:
        fetched = stamp(row["fetched_at"], "searches.fetched_at")
        if not (close <= fetched <= min(now, deadline)) or not str(row.get("query", "")).strip():
            raise ValueError(f"searches の時刻または検索内容が不正です: {row}")
    seen = set()
    for item in news.get("items", []):
        ident, scope = item["id"], item["scope"]
        if not NEWS_ID.fullmatch(ident) or ident in seen:
            raise ValueError(f"ニュースIDが不正か重複しています: {ident}")
        seen.add(ident)
        if not (scope == "market" or (scope.startswith("sector:") and scope[7:].strip())
                or (scope.startswith("code:") and scope[5:] in universe)):
            raise ValueError(f"{ident}: scope は market・sector:<業種>・code:<対象銘柄> のいずれかです")
        url = urlsplit(item["url"])
        if url.scheme != "https" or not url.hostname:
            raise ValueError(f"{ident}: 出典URLが不正です")
        for key in ("title", "source", "summary", "relevance"):
            if not str(item.get(key, "")).strip():
                raise ValueError(f"{ident}: {key} が必要です")
        if max(len(item["summary"]), len(item["relevance"])) > TEXT_LIMIT:
            raise ValueError(f"{ident}: 要約と関連は自分の言葉で {TEXT_LIMIT} 字以内にします（本文を写さない）")
        fetched = stamp(item["fetched_at"], f"{ident}.fetched_at")
        if not (close <= fetched <= min(now, deadline)):
            raise ValueError(f"{ident}: 取得時刻は判断日の大引けから翌営業日の寄付きまでです")
        if stamp(item["published"], f"{ident}.published") > fetched:
            raise ValueError(f"{ident}: 公表時刻が取得時刻より後です")


def ledger_days(root):
    folder = Path(root) / "ledger"
    return sorted(date.fromisoformat(p.name) for p in folder.iterdir() if p.is_dir()) if folder.exists() else []


def load_day(root, day):
    folder = Path(root) / "ledger" / str(day)
    parts = {}
    for name in ("input", "context", "news", "ai", "decision"):
        path = folder / f"{name}.json"
        if path.exists():
            parts[name] = read(path)
    return parts


def market(source, ledger, end):
    """Calendar sessions and quotes for every traded code from the first decision day to ``end``."""
    first = min(date.fromisoformat(p["input"]["date"]) for p in ledger.values())
    codes = set()
    for parts in ledger.values():
        config = parts["input"]["config"]
        codes |= set(config["universe"]) | {config["benchmark"]}
    calendar = source.calendar(first, end)
    sessions = sorted(d for d, trading in calendar.items() if trading and first <= d <= end)
    return sessions, {code: daily_quotes(source, code, first, end) for code in sorted(codes)}


def payouts(source, root, ledger, sessions):
    """Dividends by ex-date for every code in the ledger, and where each came from.

    ``<root>/dividends.json`` adds confirmed payouts that J-Quants does not carry, such as ETF
    distributions: ``{"13060": [{"ex_date": "2027-01-07", "amount_yen": 40, "source": "..."}]}``.
    These are cash flows, not judgments, so adding one later never changes a frozen decision.
    """
    configs = [parts["input"]["config"] for _, parts in sorted(ledger.items())]
    if not any(config.get("dividends") for config in configs):
        return None, None
    universe = {}
    for config in configs:
        universe.update(config["universe"])
    path = Path(root) / "dividends.json"
    extra = read(path) if path.exists() else {}
    merged = dict(configs[-1], universe=universe,
                  dividend_overrides={**configs[-1].get("dividend_overrides", {}), **extra})
    disclosures = {code: source.disclosures(code) for code in sorted(universe)}
    return dividend_events(sessions, merged, disclosures)


def units_for(config):
    units = {c: D(r["lot"]) for c, r in config["universe"].items()}
    units[config["benchmark"]] = D(config["benchmark_lot"])
    return units


def rebuild(ledger, sessions, prices, end, dividends=None):
    """Replay every committed decision up to and including ``end``'s open and close."""
    decided = {d: p for d, p in ledger.items() if "decision" in p}
    if not decided:
        return None, []
    first = min(decided)
    config = decided[first]["input"]["config"]
    initial = D(str(config["cash_yen"]))
    accounts = {name: Account(initial) for name in STRATEGIES}
    orders, units, fees = {}, {}, {}
    for day, parts in decided.items():
        later = [s for s in sessions if s > day]
        if later:
            orders[later[0]] = parts
        units.update(units_for(parts["input"]["config"]))
    issues = []
    for session in sessions:
        if session <= first or session > end:
            continue
        parts = orders.get(session)
        for name, account in accounts.items():
            targets, signal = {}, None
            if parts:
                plan = parts["decision"]["strategies"][name]
                held = {c: str(account.shares(c)) for c in plan["positions_before"]}
                if held != plan["positions_before"]:
                    issues.append(dict(date=parts["input"]["date"], strategy=name,
                                       reason="判断時の保有数と再計算が一致しません", stored=plan["positions_before"],
                                       rebuilt=held))
                targets = {c: D(v) for c, v in plan["target_shares"].items()}
                signal = parts["input"]["input"]["as_of"]
                fee = D(str(parts["input"]["config"]["fee_bps"])) / 10_000
                fees[name] = fee
            account.execute(targets, prices, session, fees.get(name, D(0)), units, signal, dividends)
            account.daily.append(dict(date=str(session), equity_yen=account.worth(prices, session)))
    return accounts, issues


def initial_targets(codes, budget, prices, day, fee, units):
    targets = {}
    for code in codes:
        bar = prices[code].get(day)
        if bar and bar.close:
            targets[code] = lots(budget / len(codes) / (1 + fee) / bar.close, units[code])
    return targets


def commit(source, root, day, now):
    ledger = {d: load_day(root, d) for d in ledger_days(root) if d <= day}
    parts = ledger.get(day, {})
    if "input" not in parts:
        raise ValueError(f"{day} の input.json がありません。先に prepare を実行してください")
    if "decision" in parts:
        raise ValueError(f"{day} は判断済みです。固定した判断は上書きしません")
    later = [d for d in ledger_days(root) if d > day and "decision" in load_day(root, d)]
    if later:
        raise ValueError(f"{later[0]} の判断が既にあります。日付順に固定してください")
    prepared = parts["input"]
    ahead = source.calendar(day + timedelta(days=1), day + timedelta(days=14))
    next_session = min(d for d, trading in ahead.items() if trading)
    deadline = datetime.combine(next_session, SESSION_OPEN, JAPAN.timezone)
    if now >= deadline:
        raise ValueError(f"翌営業日 {next_session} の寄付き後は判断を固定できません")
    ai, context_file, news = parts.get("ai"), parts.get("context"), parts.get("news")
    if context_file is not None and context_file["input_sha256"] != prepared["input_sha256"]:
        raise ValueError("context.json が input.json と対応していません")
    if news is not None:
        validate_news(news, prepared, deadline, now)
    if ai is not None:
        validate_ai(prepared, ai, context_file, news)
    config = prepared["config"]
    sessions, prices = market(source, ledger, day)
    dividends, _ = payouts(source, root, ledger, sessions)
    accounts, issues = rebuild(ledger, sessions, prices, day, dividends)
    if issues:
        raise ValueError(f"過去の判断を再現できません: {issues[0]}")
    first = accounts is None
    if first:
        accounts = {name: Account(D(str(config["cash_yen"]))) for name in STRATEGIES}
    item = prepared["input"]
    fee = D(str(config["fee_bps"])) / 10_000
    units = units_for(config)
    ai_views = ai["issues"] if ai else {c: dict(view="watch", reason="AI判断なし。新規購入を見送り", evidence_ids=[])
                                         for c in item["symbols"]}
    strategies = {}
    for name, account in accounts.items():
        budget = account.worth(prices, day)
        if name in ("buy_and_hold", "topix_etf"):
            codes = list(config["universe"]) if name == "buy_and_hold" else [config["benchmark"]]
            targets = initial_targets(codes, budget, prices, day, fee, units) if first else {}
            reasons = {c: "初日に等配分し継続保有" for c in codes}
        else:
            views = ai_views if name == "ai_assisted" else None
            targets, reasons = strategy_targets(account, budget, item, config, views)
        before = {c: str(account.shares(c)) for c in targets}
        strategies[name] = dict(
            positions_before=before, cash_before_yen=str(account.cash),
            equity_close_yen=str(budget) if budget is not None else None,
            target_shares={c: str(v) for c, v in targets.items()}, reasons=reasons,
            actions={c: ("buy" if targets[c] > D(n) else "sell" if targets[c] < D(n) else "hold" if D(n) else "cash_wait")
                     for c, n in before.items()})
    return dict(ledger_version=ledger_version(config), date=str(day), committed_at=now.isoformat(),
                execution_date=str(next_session), rule_version=RULE_VERSION, **version_info(),
                input_sha256=prepared["input_sha256"], ai_sha256=digest(ai) if ai else None,
                ai_missing=ai is None, context_sha256=digest(context_file) if context_file else None,
                news_sha256=digest(news) if news else None,
                news_items=len(news["items"]) if news else None, strategies=strategies)


def mean(values):
    values = [v for v in values if v is not None]
    return fmean(values) if values else None


def direction_hits(pairs):
    called = [(f, a) for f, a in pairs if f is not None and a is not None and f != 0]
    return dict(called=len(called), hits=sum((f > 0) == (a > 0) for f, a in called)) if called else None


def ranks(values):
    """Average ranks (1 = smallest), ties sharing the mean rank."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0]*len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j)/2 + 1
        i = j + 1
    return out


def spearman(xs, ys):
    if len(xs) < 3:
        return None
    rx, ry = ranks(xs), ranks(ys)
    mx, my = fmean(rx), fmean(ry)
    sx = sum((a - mx)**2 for a in rx)
    sy = sum((b - my)**2 for b in ry)
    if not sx or not sy:
        return None
    return sum((a - mx)*(b - my) for a, b in zip(rx, ry))/(sx*sy)**0.5


def rank_ic(rows, key, target="excess_total_pct"):
    """Per decision day, the rank correlation between a forecast and the outcome across issues.

    It asks whether the forecast ordered the issues correctly, which the market's common move cannot help.
    """
    days = {}
    for r in rows:
        if r[key] is not None and r[target] is not None:
            days.setdefault(r["date"], []).append((r[key], r[target]))
    values = [v for v in (spearman([a for a, _ in pairs], [b for _, b in pairs]) for pairs in days.values())
              if v is not None]
    if not values:
        return None
    return dict(days=len(values), mean=fmean(values), positive_days=sum(v > 0 for v in values))


def summarize(rows):
    summary = {}
    for horizon in HORIZONS:
        subset = [r for r in rows if r["horizon"] == horizon]
        if not subset:
            continue
        error = lambda key: mean([abs(r[key] - r["actual_pct"]) if r[key] is not None else None for r in subset])
        with_ai = [r for r in subset if r["ai_pct"] is not None]
        summary[str(horizon)] = dict(
            count=len(subset), mae_quant=error("quant_pct"), mae_zero=mean([abs(r["actual_pct"]) for r in subset]),
            ai_count=len(with_ai),
            mae_ai=mean([abs(r["ai_pct"] - r["actual_pct"]) for r in with_ai]) if with_ai else None,
            mae_quant_on_ai_rows=mean([abs(r["quant_pct"] - r["actual_pct"]) for r in with_ai
                                       if r["quant_pct"] is not None]) if with_ai else None,
            direction_quant=direction_hits([(r["quant_pct"], r["actual_pct"]) for r in subset]),
            direction_ai=direction_hits([(r["ai_pct"], r["actual_pct"]) for r in with_ai]),
            rank_ic_ai=rank_ic(with_ai, "ai_pct"),
            rank_ic_quant=rank_ic(with_ai, "quant_pct"),
            mean_actual_pct=mean([r["actual_pct"] for r in subset]),
            mean_total_pct=mean([r["total_pct"] for r in subset]),
            mean_excess_by_ai_view={v: mean([r["excess_pct"] for r in subset if r["ai_view"] == v])
                                    for v in VIEWS},
            mean_excess_total_by_ai_view={v: mean([r["excess_total_pct"] for r in subset if r["ai_view"] == v])
                                          for v in VIEWS})
    return summary


def score(source, root, end):
    days = ledger_days(root)
    ledger = {d: load_day(root, d) for d in days if d <= end}
    ledger = {d: p for d, p in ledger.items() if "input" in p}
    if not ledger:
        raise ValueError("採点できる判断がありません")
    sessions, prices = market(source, ledger, end)
    if not sessions:
        raise ValueError("採点できる取引日がありません")
    end = sessions[-1]
    if any(end not in prices[c] for c in prices):
        sessions = sessions[:-1]
        end = sessions[-1]
    dividends, dividend_basis = payouts(source, root, ledger, sessions)
    rows = []
    for day, parts in ledger.items():
        prepared = parts["input"]
        index = sessions.index(day)
        bench = prepared["config"]["benchmark"]
        ai = parts.get("ai", {}).get("issues", {})
        for code, row in prepared["input"]["symbols"].items():
            for horizon in HORIZONS:
                actual = forward_return(sessions, prices[code], index, horizon)
                if actual is None:
                    continue
                market_move = forward_return(sessions, prices[bench], index, horizon)
                total = market_total = None
                if dividends is not None:
                    total = forward_return(sessions, prices[code], index, horizon, dividends.get(code, {}))
                    market_total = forward_return(sessions, prices[bench], index, horizon, dividends.get(bench, {}))
                rows.append(dict(
                    date=str(day), code=code, horizon=horizon, end_date=str(sessions[index + horizon]),
                    actual_pct=100 * actual,
                    excess_pct=100 * (actual - market_move) if market_move is not None else None,
                    total_pct=100 * total if total is not None else None,
                    excess_total_pct=(100 * (total - market_total)
                                      if total is not None and market_total is not None else None),
                    quant_pct=row["horizons"][str(horizon)]["expected_return_pct"],
                    ai_pct=ai.get(code, {}).get("forecast_pct", {}).get(str(horizon)),
                    ai_view=ai.get(code, {}).get("view")))
    summary = summarize(rows)
    automated = summarize([r for r in rows if r["date"] >= str(AUTOMATED_FROM)])
    portfolio = None
    decided = {d: p for d, p in ledger.items() if "decision" in p}
    if decided:
        config = decided[min(decided)]["input"]["config"]
        accounts, issues = rebuild(ledger, sessions, prices, end, dividends)
        initial = D(str(config["cash_yen"]))
        portfolio = dict(as_of_close=str(end), issues=issues, strategies={
            name: dict(metrics=metrics(account, initial, dividends is not None),
                       equity_yen=account.daily[-1]["equity_yen"] if account.daily else initial,
                       positions={c: account.shares(c) for c in account.inventory if account.shares(c)},
                       cash_yen=account.cash, trades=account.trades)
            for name, account in accounts.items()})
    first = ledger[min(ledger)]["input"]["config"] if ledger else None
    return stable(dict(ledger_version=ledger_version(first), scored_through=str(end), **version_info(),
                       decision_days=len(ledger), dividend_basis=dividend_basis, summary=summary,
                       automated_from=str(AUTOMATED_FROM), summary_automated=automated, portfolio=portfolio, outcomes=rows))
