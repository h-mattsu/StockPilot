"""Forward (prospective) daily decision ledger.

Each trading day is frozen in ``<root>/ledger/<date>/``:

- ``input.json``: the quantitative input built after the 17:00 JST data cut, with its config and hash.
- ``context.json``: scheduled market events (BOJ, FOMC, US/Japan CPI, payrolls, SQ) and each issue's estimated
  results date, counted in Tokyo sessions. Built by the program after ``input.json``.
- ``news.json`` (optional): market, sector and company news an AI agent gathered after the close, with source,
  publication and fetch times and its own short summary. Checked and hashed at ``commit``.
- ``ai.json`` (optional): an AI agent's qualitative views on that exact input, written before the next open.
  Evidence ids may cite the input, ``news:<id>`` and ``event:<id>``.
- ``decision.json``: target shares for every strategy, executed at the next session's open. It keeps the hash of
  every other file of the day, and only a day with a decision committed before that open is scored. News and AI
  views are required, except for the explicit ``ai_missing`` fallback from 21:00 JST on the decision day.

Positions and cash are never stored as mutable state. They are rebuilt from the frozen decisions and
market data on every run, so a rerun of the same day gives the same answer.
"""

from collections import Counter
from copy import deepcopy
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import fmean
from urllib.parse import urlsplit

from .backtest import Account, dividend_events, lots, metrics, strategy_targets
from .files import publish
from .history import attach_qualitative, quotes as daily_quotes
from . import provenance
from .market import JAPAN, MarketDataError
from .quantitative import HORIZONS, RULE_VERSION, dated_inputs, digest, forward_return
from .review import version_info

D = Decimal
STRATEGIES = ("buy_and_hold", "topix_etf", "quantitative", "ai_assisted")
VIEWS = ("allow", "watch", "avoid")
# From this decision day on, news.json and ai.json are written only by the unattended daily run (journal 2026-12-04).
AUTOMATED_FROM = date(2026, 12, 4)
SESSION_OPEN = time(9)
LAST_TRY = time(21, 0)  # from this time on the decision day, a day may be committed without AI views (ai_missing)
LEDGER_VERSION = "forward-ledger-v1"
ABSTAIN = "abstain"  # an explicit "no forecast" for one horizon in ai.json
HASHED = ("context", "news", "ai")  # files whose content decision.json pins by hash, besides input.json
DAY_FILES = ("input", "context", "news", "ai", "decision", "seal")
TEMPORARY_FAILURE = 3  # exit code of the forward CLI when the data source failed (not the day's files)
# Days fixed before seal.json and the stricter checks; any other day meets every rule (journal 2026-12-08).
LEGACY_DAYS = {("forward-ledger-v1", d) for d in ("2026-12-01", "2026-12-02", "2026-12-04", "2026-12-07", "2026-12-08")} | \
    {("forward-ledger-v2", d) for d in ("2026-12-04", "2026-12-07", "2026-12-08")}


def ledger_version(config):
    """A ledger root may declare its own version in config.json (forward-ledger-v2 runs beside v1)."""
    return (config or {}).get("ledger_version", LEDGER_VERSION)


def stable(value):
    """The JSON form that is written to disk, so hashes survive a round trip."""
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def write(path, value, exclusive=False):
    """Publish the whole JSON at once; ``exclusive`` refuses to replace a file that already exists."""
    return publish(path, json.dumps(value, default=str, ensure_ascii=False, indent=2) + "\n", exclusive)


def plain(value):
    """``stable`` for data whose dict keys are dates (prices, dividends)."""
    if is_dataclass(value) and not isinstance(value, type):  # a Quote: its fields, not its repr
        return {f.name: plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return stable(value)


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
        forecast = row.get("forecast_pct")
        if not isinstance(forecast, dict) or set(forecast) != {str(h) for h in HORIZONS}:
            raise ValueError(f"{code}: forecast_pct には {HORIZONS} 営業日のすべてが必要です"
                             f"（予想しない期間は \"{ABSTAIN}\"）")
        for horizon, value in forecast.items():
            if value != ABSTAIN and forecast_value(value) is None:
                raise ValueError(f"{code}: forecast_pct の {horizon} 営業日は有限の数値か \"{ABSTAIN}\" です: {value!r}")


def forecast_value(value):
    """A finite forecast, or None for an abstention, a missing value or anything else (older records)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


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


def is_date(name):
    try:
        date.fromisoformat(name)
        return True
    except ValueError:
        return False


def ledger_days(root):
    folder = Path(root) / "ledger"
    return sorted(date.fromisoformat(p.name) for p in folder.iterdir() if p.is_dir()) if folder.exists() else []


def load_day(root, day, names=DAY_FILES):
    """Parsed files of one day. A file that cannot be read is an error naming the day and the file."""
    folder = Path(root) / "ledger" / str(day)
    parts = {}
    for name in names:
        path = folder / f"{name}.json"
        if path.exists():
            try:
                parts[name] = read(path)
            except (ValueError, UnicodeDecodeError) as err:
                raise ValueError(f"{day}: {name}.json を読めません（{err}）") from None
    return parts


def file_digests(folder):
    """sha256 of the bytes of every ledger file in a day folder except seal.json."""
    folder = Path(folder)
    return {f"{n}.json": sha256((folder / f"{n}.json").read_bytes()).hexdigest()
            for n in DAY_FILES if n != "seal" and (folder / f"{n}.json").exists()}


def deadline_of(execution_date):
    return datetime.combine(date.fromisoformat(str(execution_date)), SESSION_OPEN, JAPAN.timezone)


def moment(value, label):
    when = datetime.fromisoformat(str(value))
    if when.utcoffset() is None:
        raise ValueError(f"{label} にタイムゾーンがありません: {value}")
    return when


def is_legacy(parts, day):
    """One of the eight days fixed before seal.json and the stricter checks (2026-12-01 to 2026-12-08)."""
    return (ledger_version_of(parts), str(day)) in LEGACY_DAYS


def root_version(root):
    """The ledger version a root holds, from its config.json in the code repository (not from the day's files)."""
    path = Path(root) / "config.json"
    if not path.exists():
        raise ValueError(f"{root} に config.json がありません（台帳の版を決められません）")
    return ledger_version(read(path))


def expected_action(before, target):
    return "buy" if target > before else "sell" if target < before else "hold" if before else "cash_wait"


def check_decision(day, decision, legacy, config=None):
    """decision.json has every field the replay and the scoring read, with four strategies of non-negative
    share targets. With ``config`` (the day's input), each strategy may only name its own issues (the universe, or
    the benchmark for topix_etf) and every action must follow from the holdings and the target. Targets are not
    required to be whole trading units: execution trades only whole units of the difference, and a holding kept
    after a corporate action (e.g. 50 shares of a 100-share lot) is a valid target. Checked when the decision is
    built (``commit``), before it is sealed and when it is scored."""
    keys = ["ledger_version", "date", "committed_at", "execution_date", "rule_version", "input_sha256",
            "ai_missing", "strategies"] + ([] if legacy else ["mode", "config_sha256", "context_sha256", "news_sha256"])
    missing = [k for k in keys if k not in decision]
    if missing:
        raise ValueError(f"{day}: decision.json に項目がありません: {missing}")
    if not legacy and decision["mode"] != ("ai_missing" if decision["ai_missing"] else "normal"):
        raise ValueError(f"{day}: decision.json の mode と ai_missing が矛盾しています")
    strategies = decision["strategies"]
    if not isinstance(strategies, dict) or set(strategies) != set(STRATEGIES):
        raise ValueError(f"{day}: decision.json の戦略が {list(STRATEGIES)} ではありません")
    for name, plan in strategies.items():
        parts = ("positions_before", "target_shares", "reasons", "actions")
        if not isinstance(plan, dict) or any(not isinstance(plan.get(k), dict) for k in parts):
            raise ValueError(f"{day}: decision.json の {name} に {list(parts)} がそろっていません")
        if not set(plan["target_shares"]) == set(plan["positions_before"]) == set(plan["actions"]):
            raise ValueError(f"{day}: decision.json の {name} の銘柄が保有・目標・売買で一致しません")
        for code, value in [*plan["target_shares"].items(), *plan["positions_before"].items()]:
            try:
                shares = D(str(value))
            except (InvalidOperation, ValueError):
                shares = None
            if shares is None or not shares.is_finite() or shares < 0:
                raise ValueError(f"{day}: decision.json の {name} の {code} の株数が不正です: {value}")
        for code in plan["target_shares"]:
            wanted = expected_action(D(str(plan["positions_before"][code])), D(str(plan["target_shares"][code])))
            if plan["actions"][code] != wanted:
                raise ValueError(f"{day}: decision.json の {name} の {code} の売買 {plan['actions'][code]} が"
                                 f"保有と目標（{wanted}）と矛盾しています")
        if config is None:
            continue
        allowed = {config["benchmark"]} if name == "topix_etf" else set(config["universe"])
        if not set(plan["target_shares"]) <= allowed:
            raise ValueError(f"{day}: decision.json の {name} に対象外の銘柄があります: "
                             f"{sorted(set(plan['target_shares']) - allowed)}")



def ledger_version_of(parts):
    return parts.get("decision", {}).get("ledger_version") or ledger_version(parts.get("input", {}).get("config"))


def check_content(day, parts, next_session):
    """Every rule a committed day must meet, from its own files. Raises ValueError naming the day and the file.

    The legacy days keep the rules they were written under (no seal.json, no config hash in decision.json, and no
    context.json on 2026-12-01); every other day meets all of them."""
    legacy = is_legacy(parts, day)
    decision, prepared = parts.get("decision"), parts.get("input")
    if prepared is None:
        raise ValueError(f"{day}: input.json がありません")
    check_decision(day, decision, legacy, prepared.get("config"))
    if not (digest(prepared["input"]) == prepared["input_sha256"] == decision["input_sha256"]):
        raise ValueError(f"{day}: input.json の内容が確定時のハッシュと一致しません")
    if digest(prepared["config"]) != prepared.get("config_sha256"):
        raise ValueError(f"{day}: input.json の config が確定時のハッシュと一致しません")
    if "config_sha256" in decision or not legacy:
        if decision.get("config_sha256") != prepared["config_sha256"]:
            raise ValueError(f"{day}: input.json の config が decision.json の config_sha256 と一致しません")
    for name in HASHED:
        actual = digest(parts[name]) if name in parts else None
        if decision.get(f"{name}_sha256") != actual:
            raise ValueError(f"{day}: {name}.json が確定時のハッシュと一致しません"
                             f"（確定時 {decision.get(f'{name}_sha256')}、現在 {actual}）")
    missing_ai = bool(decision.get("ai_missing"))
    if missing_ai != (decision.get("ai_sha256") is None):
        raise ValueError(f"{day}: decision.json の ai_missing と ai_sha256 が矛盾しています")
    if decision["execution_date"] != str(next_session):
        raise ValueError(f"{day}: decision.json の執行日 {decision['execution_date']} が翌営業日 {next_session} と違います")
    committed = moment(decision["committed_at"], f"{day}: decision.json の committed_at")
    if committed >= deadline_of(next_session):
        raise ValueError(f"{day}: decision.json が翌営業日の寄付き以降に確定されています")
    if legacy:
        return
    if "context" not in parts:
        raise ValueError(f"{day}: context.json がありません")
    for name in ("input", "context", "decision", "news"):
        if name in parts and parts[name].get("date") != str(day):
            raise ValueError(f"{day}: {name}.json の date がフォルダの日付と違います")
    if parts["context"].get("input_sha256") != prepared["input_sha256"]:
        raise ValueError(f"{day}: context.json が input.json と対応していません")
    if "ai" in parts and parts["ai"].get("input_sha256") != prepared["input_sha256"]:
        raise ValueError(f"{day}: ai.json が input.json と対応していません")
    prepared_at = moment(prepared["prepared_at"], f"{day}: input.json の prepared_at")
    context_at = moment(parts["context"]["prepared_at"], f"{day}: context.json の prepared_at")
    if not (JAPAN.available_from(day) <= prepared_at <= context_at <= committed):
        raise ValueError(f"{day}: 入力（17時以降）→ 予定 → 確定 の順になっていません")
    if missing_ai:
        if committed < datetime.combine(day, LAST_TRY, JAPAN.timezone):
            raise ValueError(f"{day}: AI判断なしの確定が {LAST_TRY:%H:%M} より前です")
        if "news" in parts or "ai" in parts:
            raise ValueError(f"{day}: AI判断なしの確定なのに news.json か ai.json があります")
    elif "news" not in parts:
        raise ValueError(f"{day}: 通常の確定なのに news.json がありません")


def check_seal(day, folder, decision, next_session):
    """seal.json: written after decision.json was published, before the open, over the bytes of every file."""
    seal = read(folder / "seal.json")
    if seal.get("date") != str(day):
        raise ValueError(f"{day}: seal.json の date がフォルダの日付と違います")
    if seal.get("files") != file_digests(folder):
        raise ValueError(f"{day}: seal.json に記録したファイルの内容と、今のファイルが一致しません")
    sealed = moment(seal["sealed_at"], f"{day}: seal.json の sealed_at")
    if not (moment(decision["committed_at"], "committed_at") <= sealed < deadline_of(next_session)):
        raise ValueError(f"{day}: seal.json の時刻が確定から翌営業日の寄付きまでの間にありません")


def check_day(root, day, next_session, require_git=False):
    """The status of one day folder, reading only what is needed.

    - A file that git holds at HEAD but is gone from disk is an error, before anything else: deleting a recorded
      decision.json or seal.json does not turn a day into an unconfirmed one.
    - The ledger version comes from the root's config.json; a day whose files declare another version is an error,
      so a legacy day copied into another root does not get the legacy exceptions.
    - ``unconfirmed``: no decision.json, or (except the legacy days) no seal.json: never scored or traded.
      Other files of such a day are not even parsed, so a half-written ai.json cannot stop the scoring.
    - ``confirmed``: every rule holds. ``proof`` says how the timing is known from outside the files, by the
      committer time of the git commits that first added them: ``proven`` (every file of the day, seal.json
      included, was first committed before the open), ``recorded_after_open``, ``unrecorded`` (some file is not
      committed yet; ``unrecorded_files``) or ``no_git``. A file that differs from its original raises ValueError.
    """
    folder = Path(root) / "ledger" / str(day)
    tracked = provenance.tracked_names(folder)
    if tracked is None and require_git:
        raise ValueError(f"{day}: git の記録がないため原本と照合できません")
    gone = sorted(n for n in tracked or () if not (folder / n).exists())
    if gone:
        raise ValueError(f"{day}: {gone[0]} が作業ツリーにありません（git には記録済み）")
    if not (folder / "decision.json").exists():
        return dict(status="unconfirmed", reason="decision.json がない（翌営業日の寄付きまでに確定していない）")
    expected = root_version(root)
    decision = load_day(root, day, ("decision",))["decision"]
    if decision.get("ledger_version", LEDGER_VERSION) != expected:
        raise ValueError(f"{day}: decision.json の版 {decision.get('ledger_version')} がこの台帳の版 {expected} と違います")
    legacy = (expected, str(day)) in LEGACY_DAYS
    if not legacy and not (folder / "seal.json").exists():
        return dict(status="unconfirmed", reason="seal.json がない（判断の公開が寄付き前に完了したと確認できていない）")
    parts = load_day(root, day)
    if "input" in parts and ledger_version(parts["input"].get("config")) != expected:
        raise ValueError(f"{day}: input.json の版がこの台帳の版 {expected} と違います")
    check_content(day, parts, next_session)
    if not legacy:
        check_seal(day, folder, decision, next_session)
    origins = provenance.day_originals(folder, expected, day)
    if origins is None:
        return dict(status="confirmed", parts=parts, proof="no_git", recorded_at=None)
    origins.pop("_tracked")
    for name, origin in origins.items():
        if (folder / name).read_bytes() != origin["original"]:
            raise ValueError(f"{day}: {name} が原本（{origin['source']}）と一致しません")
    present = [f"{n}.json" for n in DAY_FILES if (folder / f"{n}.json").exists()]
    unrecorded = [n for n in present if n not in origins or origins[n]["recorded_at"] is None]
    if unrecorded:
        return dict(status="confirmed", parts=parts, proof="unrecorded", recorded_at=None,
                    unrecorded_files=unrecorded)
    last = max(present, key=lambda n: origins[n]["recorded_at"])
    when = origins[last]["recorded_at"]
    return dict(status="confirmed", parts=parts,
                proof="recorded_after_open" if when >= deadline_of(next_session) else "proven",
                recorded_at=when.isoformat(), source=origins[last]["source"])


def check_prepared(root, day):
    """input.json and context.json of a day on their own (before any decision)."""
    parts = load_day(root, day, ("input", "context"))
    prepared = parts.get("input")
    if prepared is None:
        raise ValueError(f"{day}: input.json がありません")
    if prepared.get("date") != str(day) or digest(prepared["input"]) != prepared.get("input_sha256") or \
            digest(prepared["config"]) != prepared.get("config_sha256"):
        raise ValueError(f"{day}: input.json の日付かハッシュが内容と一致しません")
    moment(prepared["prepared_at"], f"{day}: input.json の prepared_at")
    if "context" in parts:
        context_file = parts["context"]
        if context_file.get("date") != str(day) or context_file.get("input_sha256") != prepared["input_sha256"]:
            raise ValueError(f"{day}: context.json が input.json と対応していません")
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


def payouts(source, root, ledger, sessions, digests=None):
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
    if digests is not None:
        digests["disclosures"] = digest(plain(disclosures))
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


def trading_days(source, first, last):
    return sorted(d for d, trading in source.calendar(first, last).items() if trading)


def next_session_after(sessions, day):
    later = [s for s in sessions if s > day]
    if not later:
        raise ValueError(f"{day} の翌営業日が取引カレンダーにありません")
    return later[0]


def confirmed_days(source, root, last, require_git=False):
    """(statuses of every day folder up to ``last``, sessions used). Corrupted confirmed days raise ValueError."""
    tracked = {date.fromisoformat(n) for n in provenance.tracked_days(Path(root) / "ledger") if is_date(n)}
    days = sorted({d for d in [*ledger_days(root), *tracked] if d <= last})  # a recorded folder that is gone: error
    if not days:
        return {}, []
    sessions = trading_days(source, min(days), last + timedelta(days=14))
    return {d: check_day(root, d, next_session_after(sessions, d), require_git) for d in days}, sessions


def commit(source, root, day, now, ai_missing=False, replay=False):
    """The decision for ``day``.

    Normal mode needs input, context, news and AI views. ``ai_missing`` is the explicit fallback of the daily run
    from 21:00 JST: it fixes the day without AI views and refuses when news.json or ai.json is present (they must
    be moved away first, so the mode never depends on leftover files). Earlier days count only when confirmed.
    ``replay`` rebuilds the decision of a day that already has one (to check it), without writing anything."""
    parts = load_day(root, day, ("input", "context", "news", "ai", "decision"))
    if "input" not in parts:
        raise ValueError(f"{day} の input.json がありません。先に prepare を実行してください")
    if "decision" in parts and not replay:
        raise ValueError(f"{day} は判断済みです。固定した判断は上書きしません")
    later = [d for d in ledger_days(root) if d > day and (Path(root) / "ledger" / str(d) / "decision.json").exists()]
    if later and not replay:
        raise ValueError(f"{later[0]} の判断が既にあります。日付順に固定してください")
    statuses, calendar_days = confirmed_days(source, root, day - timedelta(days=1))
    next_session = next_session_after(trading_days(source, day, day + timedelta(days=14)), day)
    deadline = deadline_of(next_session)
    if now >= deadline:
        raise ValueError(f"翌営業日 {next_session} の寄付き後は判断を固定できません")
    prepared = check_prepared(root, day)["input"]
    ai, context_file, news = parts.get("ai"), parts.get("context"), parts.get("news")
    if context_file is None:
        raise ValueError(f"{day} の context.json がありません。先に forward context を実行してください")
    if not (moment(prepared["prepared_at"], "prepared_at") <= moment(context_file["prepared_at"], "context") <= now):
        raise ValueError(f"{day}: 入力 → 予定 → 確定 の順になっていません")
    if ai_missing:
        if now < datetime.combine(day, LAST_TRY, JAPAN.timezone):
            raise ValueError(f"AI判断なしの確定（ai_missing）は判断日の {LAST_TRY:%H:%M} 以降だけです")
        if ai is not None or news is not None:
            raise ValueError(f"{day}: AI判断なしで確定するときは news.json と ai.json を置きません（先に移す）")
    elif ai is None or news is None:
        raise ValueError(f"{day} の ai.json と news.json の両方が必要です"
                         f"（AI判断なしの確定は {LAST_TRY:%H:%M} 以降の明示的なフォールバックだけ）")
    else:
        validate_news(news, prepared, deadline, now)
        validate_ai(prepared, ai, context_file, news)
    ledger = {d: s["parts"] for d, s in statuses.items() if s["status"] == "confirmed"}
    ledger[day] = dict(input=prepared)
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
    report = dict(ledger_version=ledger_version(config), date=str(day), committed_at=now.isoformat(),
                execution_date=str(next_session), rule_version=RULE_VERSION, **version_info(),
                mode="ai_missing" if ai_missing else "normal",
                input_sha256=prepared["input_sha256"], config_sha256=prepared["config_sha256"],
                ai_sha256=digest(ai) if ai else None,
                ai_missing=ai is None, context_sha256=digest(context_file),
                news_sha256=digest(news) if news else None,
                news_items=len(news["items"]) if news else None, strategies=strategies)
    check_decision(day, stable(report), legacy=False, config=config)  # what it builds must pass its own check
    return report


def seal(root, day, clock, deadline):
    """Write seal.json over the bytes of the day's files, then check the clock once more. A seal whose writing
    ended at or after the open is removed again, so the day stays unconfirmed."""
    folder = Path(root) / "ledger" / str(day)
    sealed_at = clock()
    if sealed_at >= deadline:
        raise ValueError(f"翌営業日の寄付き（{deadline:%m-%d %H:%M}）を過ぎたため、確定を完了できません")
    path = write(folder / "seal.json", dict(date=str(day), sealed_at=sealed_at.isoformat(),
                                            files=file_digests(folder)), exclusive=True)
    if clock() >= deadline:
        path.unlink()
        raise ValueError(f"seal.json の保存が翌営業日の寄付き（{deadline:%m-%d %H:%M}）を過ぎたため、取り消しました")
    return path


def commit_day(source, root, day, clock, ai_missing=False):
    """Build the decision, publish decision.json, then seal it, reading ``clock()`` (the real clock in the CLI)
    before and after each write. If the open passes while writing, the files this call wrote are removed and the
    day is not confirmed. A process killed in between leaves decision.json without seal.json: also unconfirmed."""
    report = commit(source, root, day, clock(), ai_missing)
    deadline = deadline_of(report["execution_date"])
    if clock() >= deadline:
        raise ValueError(f"翌営業日 {report['execution_date']} の寄付きを過ぎたため、判断を公開しません")
    path = write(Path(root) / "ledger" / str(day) / "decision.json", report, exclusive=True)
    try:
        if clock() >= deadline:
            raise ValueError(f"decision.json の保存が翌営業日 {report['execution_date']} の寄付きを過ぎたため、取り消しました")
        seal(root, day, clock, deadline)
    except BaseException:
        path.unlink()
        raise
    return report


SHARED = ("ai_missing", "mode", "input_sha256", "news_sha256", "ai_sha256", "execution_date")
SHARED_FROM = {"forward-ledger-v2": "forward"}  # a root of this version takes its views from this sibling folder


def shared_state(source_root, target_root, day):
    """Whether ``target_root``'s day was decided from ``source_root``'s confirmed day: (state, detail).

    ``match``: the source day passes every check for the same next session, both have the same input, and mode,
    views and next session are equal. Otherwise ``no_target``, ``no_source``, ``source_invalid`` (with the error),
    ``source_unconfirmed``, ``different_input`` or ``mismatch`` (with the fields). Only ``match`` may be collected
    or compared formally; the others are never taken as a match."""
    origin, folder = (Path(r) / "ledger" / str(day) for r in (source_root, target_root))
    if not (folder / "decision.json").exists():
        return "no_target", []
    if not (origin / "decision.json").exists():
        return "no_source", []
    target = read(folder / "decision.json")
    try:
        state = check_day(source_root, day, date.fromisoformat(target["execution_date"]))
    except (ValueError, KeyError, TypeError) as err:
        return "source_invalid", [str(err)]
    if state["status"] != "confirmed":
        return "source_unconfirmed", [state["reason"]]
    source = state["parts"]["decision"]
    if read(origin / "input.json")["input_sha256"] != read(folder / "input.json")["input_sha256"]:
        return "different_input", []
    differ = [k for k in SHARED if source.get(k) != target.get(k)]
    return ("mismatch", differ) if differ else ("match", [])


def same(a, b):
    """Equal JSON values, where two strings that are both decimal numbers compare as numbers ("1.50" == "1.5")."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, str) and isinstance(b, str) and a != b:
        try:
            x, y = D(a), D(b)
        except (InvalidOperation, ValueError):
            return False
        return x.is_finite() and y.is_finite() and x == y
    return a == b


REPLAYED = ("ledger_version", "date", "committed_at", "execution_date", "rule_version", "mode", "input_sha256",
            "config_sha256", "ai_sha256", "ai_missing", "context_sha256", "news_sha256", "news_items", "strategies")


def seal_pending(root, day, clock, next_session, source=None):
    """Seal a decision that a stopped run published but did not seal, if it is still before the open and every
    rule holds. With ``source`` the decision is also rebuilt from the same files and market data and must match
    field by field (a well-formed but changed target is refused). Returns True when sealed."""
    folder = Path(root) / "ledger" / str(day)
    if (folder / "seal.json").exists() or not (folder / "decision.json").exists():
        return False
    parts = load_day(root, day)
    check_content(day, parts, next_session)
    if source is not None:
        decision = parts["decision"]
        again = stable(commit(source, root, day, moment(decision["committed_at"], "committed_at"),
                              bool(decision["ai_missing"]), replay=True))
        differ = [k for k in REPLAYED if not same(again.get(k), decision.get(k))]
        if differ:
            raise ValueError(f"{day}: decision.json が同じ入力からの再計算と一致しません: {differ}")
    seal(root, day, clock, deadline_of(next_session))
    return True


def mean(values):
    values = [v for v in values if v is not None]
    return fmean(values) if values else None


def direction_hits(pairs):
    """Up or down calls (a 0% forecast is no call). A flat outcome (0%) is a miss for either call."""
    called = [(f, a) for f, a in pairs if f is not None and a is not None and f != 0]
    if not called:
        return None
    return dict(called=len(called), hits=sum((f > 0 and a > 0) or (f < 0 and a < 0) for f, a in called),
                flat_actual=sum(a == 0 for _, a in called))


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


def rank_ic(rows, key, target="excess_total_pct", all_days=None, compare=None, missing=()):
    """Per decision day, the rank correlation between a forecast and the outcome across issues.

    It asks whether the forecast ordered the issues correctly, which the market's common move cannot help. Only
    rows where ``key`` and ``compare`` (the other forecast, so AI and quantitative use the same rows) both exist.
    The share of positive days is given over the computable days and over ``all_days`` (every matured scored day,
    taken from the calendar, so a day without forecasts or without prices still counts as not positive). Days that
    do not count are listed by reason: ``no_outcome_days`` (an outcome is missing for any issue of the day: a price
    or the benchmark; ``missing`` names the days whose rows were dropped for a missing price. Such a day is never
    positive, even if the remaining issues ranked well), ``no_forecast_days`` and ``not_computable`` (every forecast
    or outcome equal)."""
    days, forecasted, incomplete = {}, set(), set(missing)
    for r in rows:
        if r[key] is None or (compare and r[compare] is None):
            continue
        forecasted.add(r["date"])
        if r[target] is None:
            incomplete.add(r["date"])
        else:
            days.setdefault(r["date"], []).append((r[key], r[target]))
    days = {d: pairs for d, pairs in days.items() if d not in incomplete}
    per_day = {d: spearman([a for a, _ in pairs], [b for _, b in pairs]) for d, pairs in sorted(days.items())}
    values = [v for v in per_day.values() if v is not None]
    everything = sorted(set(all_days if all_days is not None else forecasted) | forecasted)
    if not everything:
        return None
    positive = sum(v > 0 for v in values)
    return dict(days=len(values), mean=fmean(values) if values else None, positive_days=positive,
                days_with_rows=len(per_day), matured_days=len(everything),
                not_computable=[d for d, v in per_day.items() if v is None],
                no_forecast_days=[d for d in everything if d not in forecasted and d not in incomplete],
                no_outcome_days=[d for d in everything if d in incomplete],
                positive_share_of_computable=[positive, len(values)],
                positive_share_of_all_days=[positive, len(everything)], per_day=per_day)


def rank_ic_common(rows, target="excess_total_pct"):
    """AI and quantitative rank correlations on the days where both can be computed."""
    ai, quant = rank_ic(rows, "ai_pct", target, compare="quant_pct"), rank_ic(rows, "quant_pct", target, compare="ai_pct")
    if not ai or not quant or not ai["days"] or not quant["days"]:
        return None
    common = [d for d, v in ai["per_day"].items() if v is not None and quant["per_day"].get(d) is not None]
    if not common:
        return None
    a, q = [ai["per_day"][d] for d in common], [quant["per_day"][d] for d in common]
    return dict(days=len(common), mean_ai=fmean(a), mean_quant=fmean(q), positive_ai=sum(v > 0 for v in a),
                positive_quant=sum(v > 0 for v in q), ai_higher_days=sum(x > y for x, y in zip(a, q)))


def drop_per_day(ic):
    return {k: v for k, v in ic.items() if k != "per_day"} if ic else None


def summarize(rows, pending=None, matured=None, missing=None):
    """Per horizon. AI, quantitative and zero forecasts are compared on the same rows: the issues, days and horizon
    with a finite AI forecast and a quantitative forecast. Rows without one are counted by reason, not dropped
    silently, and the quantitative forecast is also scored on every row it has. ``pending`` counts the rows of
    scored days that have no outcome yet (``not_matured``) or no price (``actual_missing``)."""
    summary = {}
    for horizon in HORIZONS:
        subset = [r for r in rows if r["horizon"] == horizon]
        waiting = (pending or {}).get(horizon, {})
        if not subset:
            days = (matured or {}).get(horizon, [])
            if waiting or days:  # matured days without any outcome still count, as 0 of N
                gone = (missing or {}).get(horizon, ())
                summary[str(horizon)] = dict(
                    count=0, pending=waiting, matured_days=len(days),
                    rank_ic_ai=drop_per_day(rank_ic([], "ai_pct", all_days=days, missing=gone)),
                    rank_ic_quant=drop_per_day(rank_ic([], "quant_pct", all_days=days, missing=gone)))
            continue
        error = lambda key, rs: mean([abs(r[key] - r["actual_pct"]) for r in rs]) if rs else None
        quant_rows = [r for r in subset if r["quant_pct"] is not None]
        with_ai = [r for r in subset if r["ai_pct"] is not None]
        compared = [r for r in with_ai if r["quant_pct"] is not None]
        status = Counter(r["ai_status"] for r in subset)
        days = sorted((matured or {}).get(horizon) or {r["date"] for r in subset})  # every matured scored day
        drop = drop_per_day
        summary[str(horizon)] = dict(
            count=len(subset), pending=waiting, quant_count=len(quant_rows),
            quant_missing=len(subset) - len(quant_rows),
            mae_quant=error("quant_pct", quant_rows),
            mae_zero=mean([abs(r["actual_pct"]) for r in quant_rows]) if quant_rows else None,
            direction_quant=direction_hits([(r["quant_pct"], r["actual_pct"]) for r in quant_rows]),
            ai_count=len(with_ai), ai_forecast_rate=len(with_ai) / len(subset),
            ai_excluded={k: v for k, v in sorted(status.items()) if k != "forecast"},
            compared_count=len(compared),
            mae_ai=error("ai_pct", compared),
            mae_quant_on_ai_rows=error("quant_pct", compared),
            mae_zero_on_ai_rows=mean([abs(r["actual_pct"]) for r in compared]) if compared else None,
            direction_ai=direction_hits([(r["ai_pct"], r["actual_pct"]) for r in compared]),
            direction_quant_on_ai_rows=direction_hits([(r["quant_pct"], r["actual_pct"]) for r in compared]),
            rank_ic_ai=drop(rank_ic(subset, "ai_pct", all_days=days, compare="quant_pct",
                                    missing=(missing or {}).get(horizon, ()))),
            rank_ic_quant=drop(rank_ic(subset, "quant_pct", all_days=days, compare="ai_pct",
                                       missing=(missing or {}).get(horizon, ()))),
            rank_ic_common=rank_ic_common(compared),
            mean_actual_pct=mean([r["actual_pct"] for r in subset]),
            mean_total_pct=mean([r["total_pct"] for r in subset]),
            mean_excess_by_ai_view={v: mean([r["excess_pct"] for r in subset if r["ai_view"] == v])
                                    for v in VIEWS},
            mean_excess_total_by_ai_view={v: mean([r["excess_total_pct"] for r in subset if r["ai_view"] == v])
                                          for v in VIEWS})
    return summary


def ai_forecast(decision, ai, code, horizon):
    """(forecast or None, status) for one scored row."""
    if decision.get("ai_missing"):
        return None, "ai_missing"
    raw = (ai or {}).get("issues", {}).get(code, {}).get("forecast_pct", {}).get(str(horizon))
    if raw == ABSTAIN:
        return None, "abstained"
    value = forecast_value(raw)
    return (value, "forecast") if value is not None else (None, "not_recorded")


def data_basis(root, sessions, prices, dividends, disclosures_sha256, fetched_at):
    """Which market data the scores were computed from: hashes and the fetch time, so a later correction of prices,
    dividends or the calendar shows up as a different basis instead of silently changing the result."""
    extra = Path(root) / "dividends.json"
    return dict(fetched_at=fetched_at, sessions=[str(sessions[0]), str(sessions[-1]), len(sessions)],
                calendar_sha256=digest([str(s) for s in sessions]),
                prices={code: dict(sha256=digest(plain(bars)), first=str(min(bars)) if bars else None,
                                   last=str(max(bars)) if bars else None, count=len(bars))
                        for code, bars in sorted(prices.items())},
                dividends_sha256=digest(plain(dividends)) if dividends is not None else None,
                dividends_file_sha256=sha256(extra.read_bytes()).hexdigest() if extra.exists() else None,
                disclosures_sha256=disclosures_sha256)


def comparison_reasons(statuses, unproven, issues, strategies, lapsed=None):
    """Why the strategy comparison is only a reference (empty: formal). Formal needs every confirmed day proven by
    git before its open, a replay that matches every stored holding, and every metric the adoption rule reads."""
    reasons = []
    no_git = [str(d) for d, s in statuses.items() if s["status"] == "confirmed" and s.get("proof") == "no_git"]
    if no_git:
        reasons.append(f"git の記録で確かめていない日: {', '.join(no_git)}")
    late = [u["date"] for u in unproven]
    if late:
        reasons.append(f"寄付き前の確定を証明できない日: {', '.join(late)}")
    if issues:
        reasons.append(f"再計算が判断時の保有と一致しない: {len(issues)} 件")
    for name, orders in sorted((lapsed or {}).items()):
        if orders:  # an open missing in the data cannot be told from a stock that did not trade
            reasons.append(f"{name} の注文が始値欠損で失効: {', '.join(f'{o['date']} {o['code']}' for o in orders)}")
    for name, values in strategies.items():
        missing = [k for k in ("cumulative_return_pct", "max_drawdown_pct") if values.get(k) is None]
        if missing:
            reasons.append(f"{name} の {', '.join(missing)} が出せない（{values.get('missing', '終値の欠損')}）")
    return reasons


def score(source, root, end, require_git=False, now=None, snapshot=None, source_root=None):
    """Score the confirmed days (decision.json, seal.json, every rule and, with git, every original intact).

    Days are classified before their files are read. ``unconfirmed`` lists day folders without a confirmed decision
    and sessions without a folder between the first and the last day folder. Forecasts are scored only for days whose decision was recorded before the open
    (``proven``, or ``no_git`` outside a repository unless ``require_git``); other confirmed days still trade in the
    portfolio, which must replay every confirmed decision, and are listed in ``unproven``. ``require_git`` (the CLI)
    refuses a ledger that is not in git. ``snapshot`` (a dict) receives the sessions, prices and dividends used."""
    statuses, _ = confirmed_days(source, root, end, require_git)
    unconfirmed = [dict(date=str(d), reason=s["reason"]) for d, s in statuses.items() if s["status"] != "confirmed"]
    ledger = {d: s["parts"] for d, s in statuses.items() if s["status"] == "confirmed"}
    scored = {d for d, s in statuses.items() if s["status"] == "confirmed" and s["proof"] in ("proven", "no_git")}
    unproven = [dict(date=str(d), proof=s["proof"], recorded_at=s.get("recorded_at"),
                     **({"unrecorded_files": s["unrecorded_files"]} if "unrecorded_files" in s else {}))
                for d, s in statuses.items() if s["status"] == "confirmed" and d not in scored]
    if not ledger:
        raise ValueError(f"採点できる確定済みの判断がありません（未確定 {len(unconfirmed)} 日）")
    sessions, prices = market(source, ledger, end)
    if not sessions:
        raise ValueError("採点できる取引日がありません")
    end = sessions[-1]
    if all(end not in prices[c] for c in prices):  # the day's prices are not published yet
        sessions = sessions[:-1]
        end = sessions[-1]
    # A price missing for some issues on a session is a missing outcome for them (actual_missing), not a reason to
    # shorten the calendar; the portfolio then reports the missing close in comparison_reasons.
    known = {str(d) for d in statuses}
    unconfirmed += [dict(date=str(s), reason="判断日のフォルダがない（入力を作れなかった）")
                    for s in sessions if str(s) not in known and s < max(statuses)]
    unconfirmed.sort(key=lambda u: u["date"])
    digests = {}
    dividends, dividend_basis = payouts(source, root, ledger, sessions, digests)
    rows, waiting = [], []
    for day, parts in ledger.items():
        if day not in scored:
            continue
        prepared = parts["input"]
        index = sessions.index(day)
        bench = prepared["config"]["benchmark"]
        ai = parts.get("ai", {}).get("issues", {})
        for code, row in prepared["input"]["symbols"].items():
            for horizon in HORIZONS:
                actual = forward_return(sessions, prices[code], index, horizon)
                if actual is None:
                    reason = "not_matured" if index + horizon >= len(sessions) else "actual_missing"
                    waiting.append((str(day), horizon, reason))
                    continue
                market_move = forward_return(sessions, prices[bench], index, horizon)
                ai_pct, ai_status = ai_forecast(parts["decision"], parts.get("ai"), code, horizon)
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
                    quant_pct=forecast_value(row["horizons"][str(horizon)]["expected_return_pct"]),
                    ai_pct=ai_pct, ai_status=ai_status,
                    ai_view=ai.get(code, {}).get("view")))
    matured = {h: [str(d) for d in sorted(scored) if sessions.index(d) + h < len(sessions)] for h in HORIZONS}

    def part(since):
        """summarize() arguments for the scored days from ``since``: rows, pending counts, matured, missing."""
        pending, missing = {}, {}
        for day, horizon, reason in waiting:
            if day >= since:
                pending.setdefault(horizon, Counter())[reason] += 1
                if reason == "actual_missing":
                    missing.setdefault(horizon, set()).add(day)
        return ([r for r in rows if r["date"] >= since], {h: dict(sorted(c.items())) for h, c in pending.items()},
                {h: [d for d in days if d >= since] for h, days in matured.items()}, missing)

    summary = summarize(*part(""))
    automated = summarize(*part(str(AUTOMATED_FROM)))
    config = ledger[min(ledger)]["input"]["config"]
    accounts, issues = rebuild(ledger, sessions, prices, end, dividends)
    initial = D(str(config["cash_yen"]))
    # Later decisions were built on the trades of unproven days, so the replay keeps them; while any is in the
    # window the strategy comparison is only a reference, not a result for adopting or rejecting a rule.
    strategies = {name: metrics(account, initial, dividends is not None) for name, account in accounts.items()}
    reasons = comparison_reasons(statuses, unproven, issues, strategies,
                                 {name: account.missing for name, account in accounts.items()})
    if source_root is not None:  # a root whose views are shared from another: each day must match its source
        unmatched = []
        for day in sorted(ledger):
            state, detail = shared_state(source_root, root, day)
            if state != "match":
                unmatched.append(f"{day} {state}{' ' + ', '.join(detail) if detail else ''}")
        if unmatched:
            reasons.append(f"共有元 {source_root} と同じ条件だと確かめられない日: {'; '.join(unmatched)}")
    portfolio = dict(as_of_close=str(end), issues=issues, unproven_days=[u["date"] for u in unproven],
                     comparison="reference" if reasons else "formal", comparison_reasons=reasons, strategies={
        name: dict(metrics=strategies[name],
                   equity_yen=account.daily[-1]["equity_yen"] if account.daily else initial,
                   positions={c: account.shares(c) for c in account.inventory if account.shares(c)},
                   cash_yen=account.cash, trades=account.trades)
        for name, account in accounts.items()})
    fetched_at = (now or datetime.now(JAPAN.timezone)).isoformat()
    if snapshot is not None:
        snapshot.update(fetched_at=fetched_at, sessions=[str(s) for s in sessions], prices=plain(prices),
                        dividends=plain(dividends))
    return stable(dict(ledger_version=ledger_version(config), scored_through=str(end), **version_info(),
                       decision_days=len(ledger), scored_days=len(scored), unconfirmed_days=len(unconfirmed),
                       unconfirmed=unconfirmed, unproven=unproven,
                       proof_basis="git のコミッター時刻（記録用リポジトリのローカル時計。外部の受領時刻ではない）",
                       proof={str(d): s["proof"] for d, s in statuses.items() if s["status"] == "confirmed"},
                       data_basis=data_basis(root, sessions, prices, dividends, digests.get("disclosures"), fetched_at),
                       dividend_basis=dividend_basis, summary=summary,
                       automated_from=str(AUTOMATED_FROM), summary_automated=automated, portfolio=portfolio,
                       outcomes=rows))
