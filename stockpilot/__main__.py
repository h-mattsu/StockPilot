"""StockPilot command line."""

import argparse
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import json
import os
import sys

from .analysis import ModelError, analyze_stock
from .files import publish
from .jquants import JQuantsMarketData, issue_code
from .market import JAPAN, MarketDataError
from .openai_analyzer import DEFAULT_MODEL, OpenAIStockAnalyzer
from .research import research_candidates
from .scan import run_scan


def watchlist_code(value: str) -> str:
    try:
        return issue_code(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def exit_plan_error(parser, args):
    """The exit plan is decided when buying: stop and deadline always, the take-profit unless --no-target says so."""
    if args.no_target and args.target_pct is not None:
        parser.error("--no-target and --target-pct cannot be used together")
    if args.target_limit and args.target_pct is None:
        parser.error("--target-limit needs --target-pct: the limit sell is placed at that return")
    if args.stop_pct is None or args.max_sessions is None or (args.target_pct is None and not args.no_target):
        parser.error("--target-pct (or --no-target), --stop-pct and --max-sessions are required: "
                     "decide the exit when buying")


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m stockpilot")
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan", help="Screen TSE Prime and propose watchlist changes")
    scan.add_argument("--date", type=date.fromisoformat, help="Trading date (default: today in JST)")
    scan.add_argument("--watch", type=watchlist_code, action="append", default=[],
                      help="Existing watchlist code (repeatable)")
    analyze = commands.add_parser("analyze", help="Analyze one issue by calling a model API (optional; current adapter: OpenAI)")
    analyze.add_argument("code", type=watchlist_code, help="Issue code")
    analyze.add_argument("--date", type=date.fromisoformat,
                         help="Trading date (default: today in JST)")
    analyze.add_argument("--question", default="この銘柄の値動きと注目点を説明してください。",
                         help="Question to answer about the issue")
    research = commands.add_parser("research", help="Collect evidence for the market scan candidates")
    research.add_argument("--date", type=date.fromisoformat, required=True, help="Trading date")
    research.add_argument("--code", type=watchlist_code, action="append", default=[],
                          help="Limit research to this scan candidate (repeatable)")
    evidence = commands.add_parser("evidence", help="Collect point-in-time evidence for one issue")
    evidence.add_argument("--code", required=True, type=watchlist_code)
    evidence.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    evidence.add_argument("--policy-query", help="Industry or policy search terms for the US Federal Register")
    evidence.add_argument("--benchmark", type=watchlist_code, action="append", default=[],
                          help="Benchmark ETF or peer issue code (repeatable)")
    evidence.add_argument("--materials", help="JSON of reviewed source material and publication dates")
    evidence.add_argument("--previous", help="Earlier evidence JSON for the same issue")
    events = commands.add_parser("events", help="Find research candidates from material TDnet headlines")
    events.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    review_parser = commands.add_parser("review", help="Evaluate a saved evidence JSON (an agent's --assessment, or a model API call)")
    review_parser.add_argument("evidence_file")
    review_parser.add_argument("--assessment", help="Validate an AI agent's assessment JSON offline")
    decision_parser = commands.add_parser("decision", help="Evaluate a new purchase or existing position")
    decision_parser.add_argument("evidence_file")
    decision_parser.add_argument("--case", required=True, help="Decision context JSON")
    decision_parser.add_argument("--assessment", help="Validate an AI agent's decision JSON offline")
    portfolio_parser = commands.add_parser("portfolio", help="Compare portfolio allocations for user review")
    portfolio_parser.add_argument("plan_file")
    portfolio_parser.add_argument("--quant-inputs", help="Quantitative inputs by trading date")
    portfolio_parser.add_argument("--hypothetical", action="store_true",
                                  help="Compare manually specified scenarios without a trade proposal")
    portfolio_parser.add_argument("--horizon", type=int, help="Estimate horizon in trading sessions")
    quantify = commands.add_parser("quantify", help="Build a quantitative input for one decision date")
    quantify.add_argument("config_file")
    quantify.add_argument("--date", required=True, type=date.fromisoformat)
    prepare = commands.add_parser("backtest-inputs", help="Collect date-cutoff inputs for an AI backtest")
    prepare.add_argument("config_file")
    replay_parser = commands.add_parser("backtest", help="Replay a frozen daily strategy on market data")
    replay_parser.add_argument("config_file")
    replay_parser.add_argument("--inputs", required=True)
    replay_parser.add_argument("--ai-decisions", help="Saved daily AI qualitative decisions")
    comparison = commands.add_parser("backtest-diagnostics", help="Freeze or score five-session comparisons")
    steps = comparison.add_subparsers(dest="comparison_step", required=True)
    freeze_parser = steps.add_parser("freeze")
    freeze_parser.add_argument("config_file")
    freeze_parser.add_argument("inputs_file")
    freeze_parser.add_argument("ai_decisions_file")
    score_parser = steps.add_parser("score")
    score_parser.add_argument("frozen_file")
    score_parser.add_argument("results_file")
    screen_parser = commands.add_parser("screen", help="Rank buyable TSE Prime stocks for medium-term research")
    screen_parser.add_argument("--date", type=date.fromisoformat, help="Trading date (default: today in JST)")
    screen_parser.add_argument("--max-lot-yen", type=Decimal, default=Decimal("900000"),
                               help="Exclude stocks whose 100-share lot costs more (0 = no limit)")
    screen_parser.add_argument("--min-turnover-yen", type=Decimal, default=Decimal("500000000"))
    screen_parser.add_argument("--top", type=int, default=20)
    screen_parser.add_argument("--rule", choices=("v1", "v2"), default="v2",
                               help="v2 scales value and quality down when forecast net income exceeds core profit")
    screen_parser.add_argument("--max-per-sector", type=int, default=2)
    screen_parser.add_argument("--market", action="append", choices=("prime", "standard", "growth"),
                               help="Rank these TSE markets together (repeatable; default: prime, as in the ledger)")
    screen_parser.add_argument("--code", action="append", default=[],
                               help="Also report this code's place in the full ranking or why it was excluded")
    screen_check = commands.add_parser("screen-backtest", help="Replay the candidate screen on past dates")
    screen_check.add_argument("--start", required=True, type=date.fromisoformat)
    screen_check.add_argument("--end", required=True, type=date.fromisoformat)
    screen_check.add_argument("--step", type=int, default=20, help="Sessions between screen dates")
    screen_check.add_argument("--max-lot-yen", type=Decimal, default=Decimal("900000"))
    screen_check.add_argument("--top", type=int, default=20)
    screen_check.add_argument("--rule", choices=("v1", "v2"), default="v2")
    held = commands.add_parser("holdings", help="Record the user's real holdings and check them once a day")
    held.add_argument("holdings_step", choices=("add", "fill", "sell", "plan", "check", "alerts", "show", "precheck", "top20",
                                                "preopen", "disclosures", "funds"),
                      help="alerts: print what the newest check asks the user to act on, once (for the notification); "
                           "precheck: cost, cash left, concentration and loss in yen before buying --shares at --price; "
                           "preopen: before the open, last night's US session and the actions of the latest check; "
                           "disclosures: before the open, the TDnet disclosures of the watched and held stocks; "
                           "top20: the evening's candidate screen saved for the check (stockpilot.daily_picks); "
                           "funds: the broker's buying power (--buying-power, or --cash before the resting buys) with "
                           "the number (--open-buys) and yen (--open-buys-yen) of the resting buy orders, for the page's order plan")
    held.add_argument("--file", default="data/holdings/holdings.json", help="Holdings file (personal, not in git)")
    held.add_argument("--reports", default="data/holdings/reports")
    held.add_argument("--watchlist", default="data/holdings/watchlist.json",
                      help="Watchlist checked with the holdings when the file exists (personal, not in git)")
    held.add_argument("--date", type=date.fromisoformat, help="Purchase, sale or check date (default: today in JST)")
    held.add_argument("--code")
    held.add_argument("--bought-on", type=date.fromisoformat,
                      help="For fill, sell or plan: which purchase, when the code is held from more than one day")
    held.add_argument("--shares", type=int)
    held.add_argument("--price", type=Decimal, help="Fill price in yen")
    held.add_argument("--name")
    held.add_argument("--reason", action="append", default=[], help="Why it was bought (repeatable)")
    held.add_argument("--break", dest="breaks", action="append", default=[],
                      help="Event that would break the reason (repeatable)")
    held.add_argument("--target-pct", type=float, help="Swing exit plan: take profit at this close return, e.g. 8")
    held.add_argument("--no-target", action="store_true",
                      help="Swing exit plan without a take-profit: sell at the stop or the deadline only")
    held.add_argument("--stop-order", action="store_true",
                      help="The stop is a stop order placed on the purchase day; the check reports when the low reaches it")
    held.add_argument("--exit-at-close", action="store_true",
                      help="The deadline is a sale at the close of the --max-sessions-th session (told the evening before)")
    held.add_argument("--target-limit", action="store_true",
                      help="The take-profit is a limit sell order placed on the purchase day at --target-pct; "
                           "the check reports when the session high reaches it")
    held.add_argument("--stop-pct", type=float, help="Swing exit plan: cut the loss at this close return, e.g. -5")
    held.add_argument("--max-sessions", type=int, help="Swing exit plan: exit after this many sessions, e.g. 15")
    held.add_argument("--cash", type=Decimal, help="For precheck: cash in the account now, in yen; for funds: cash before "
                                                   "the resting buy orders are taken off")
    held.add_argument("--buying-power", type=int, help="For funds: the broker's buying power in yen, after its resting buy orders")
    held.add_argument("--open-buys", type=int, help="For funds: buy orders resting at the broker now (0 when none)")
    held.add_argument("--open-buys-yen", type=int, help="For funds: the yen of those orders together")
    held.add_argument("--at", type=datetime.fromisoformat, help="For funds: when it was read (with a time zone; default: now)")
    held.add_argument("--funds", default="data/holdings/funds.json", help="Buying power file (personal, not in git)")
    held.add_argument("--broker", default="data", help="Folder of the broker's order CSV files (not in git)")
    acct = commands.add_parser("account", help="Month-end account total and deposits: the whole account against 1306")
    acct.add_argument("account_step", choices=("record", "flow", "report", "show"),
                      help="record: the account total and cash on --date; flow: a deposit (+) or withdrawal (-)")
    acct.add_argument("--file", default="data/holdings/account.json", help="Account file (personal, not in git)")
    acct.add_argument("--date", type=date.fromisoformat, help="Day of the total or the flow (default: today in JST)")
    acct.add_argument("--total", type=Decimal, help="Account total in yen (stocks at the close and cash)")
    acct.add_argument("--cash", type=Decimal, help="Cash in the account in yen")
    acct.add_argument("--yen", type=Decimal, help="Deposit (positive) or withdrawal (negative) in yen")
    acct.add_argument("--note")
    watch = commands.add_parser("watchlist", help="Stocks to buy only when conditions set in advance are met")
    watch.add_argument("watch_step", choices=("add", "remove", "show"))
    watch.add_argument("--file", default="data/holdings/watchlist.json", help="Watchlist file (personal, not in git)")
    watch.add_argument("--date", type=date.fromisoformat, help="Day the entry is added or removed (default: today)")
    watch.add_argument("--code")
    watch.add_argument("--name")
    watch.add_argument("--reason", action="append", default=[], help="Why it is watched (repeatable)")
    watch.add_argument("--break", dest="breaks", action="append", default=[],
                       help="Event that would end the watch (repeatable)")
    watch.add_argument("--buy-at-or-below", type=float, help="Buy condition: close at or below this price")
    watch.add_argument("--buy-at-or-above", type=float, help="Buy condition: close at or above this price")
    watch.add_argument("--above-sma", type=int, help="Buy condition: close above its N-session average")
    watch.add_argument("--below-sma", type=int, help="Buy condition: close below its N-session average")
    watch.add_argument("--not-before", type=date.fromisoformat, help="Buy condition: not before this day")
    watch.add_argument("--cancel-below", type=float, help="End the watch when the close is below this price")
    watch.add_argument("--until", type=date.fromisoformat, help="Last day of the watch (required for add)")
    watch.add_argument("--max-loss-yen", type=int, help="Loss accepted at the stop; sets the share count")
    watch.add_argument("--target-pct", type=float, help="Exit plan once bought: take profit, e.g. 10")
    watch.add_argument("--no-target", action="store_true",
                       help="Exit plan without a take-profit: sell at the stop or the deadline only")
    watch.add_argument("--stop-order", action="store_true", help="Once bought, the stop is a stop order")
    watch.add_argument("--exit-at-close", action="store_true",
                       help="Once bought, the deadline is a sale at the close of the last session")
    watch.add_argument("--target-limit", action="store_true",
                       help="Once bought, the take-profit is a limit sell order at --target-pct")
    watch.add_argument("--stop-pct", type=float, help="Exit plan once bought: stop, e.g. -8")
    watch.add_argument("--max-sessions", type=int, help="Exit plan once bought: sessions, e.g. 20")
    watch.add_argument("--note")
    screen_ledger = commands.add_parser("screen-ledger", help="Freeze or score the daily full screen ranking")
    screen_ledger.add_argument("ledger_step", choices=("record", "score", "verify"))
    screen_ledger.add_argument("--root", default="records/screen-ledger", help="Folder for the ranking files (records repo)")
    screen_ledger.add_argument("--data", default="data/screen-ledger", help="Folder for raw inputs (not in git)")
    screen_ledger.add_argument("--date", type=date.fromisoformat, help="Decision date (default: today in JST)")
    screen_ledger.add_argument("--fins", default="data/supply/fins_summary",
                               help="score: cached financial summaries used to rebuild candidate-screen-v2")
    forward = commands.add_parser("forward", help="Prospective daily ledger: prepare, context, commit, score")
    forward.add_argument("forward_step", choices=("prepare", "context", "commit", "score"))
    forward.add_argument("--root", default="docs/forward", help="Ledger folder with config.json")
    forward.add_argument("--date", type=date.fromisoformat, help="Decision date (default: today in JST)")
    forward.add_argument("--ai-missing", action="store_true",
                         help="commit: fix the day without AI views (from 21:00 JST, with no news.json or ai.json)")
    trades_parser = commands.add_parser("trades", help="Sum up the user's own trades from the broker's order CSV files")
    trades_parser.add_argument("--folder", default="data", help="Folder holding stockorder(JP)_YYYYMMDD*.csv (not in git)")
    trades_parser.add_argument("--out", default="data/trades", help="Where report.md and trades.json are written")
    trades_parser.add_argument("--watchlist", default="data/holdings/watchlist.json",
                               help="Its rules give the per-stock limits (max_shares, max_yen) to check")
    watch_page = commands.add_parser("watch-page", help="The watchlist in buying order with limit prices, for the user's doc")
    watch_page.add_argument("--date", type=date.fromisoformat, help="Session of the evening check (default: today)")
    watch_page.add_argument("--reports", default="data/holdings/reports")
    watch_page.add_argument("--watchlist", default="data/holdings/watchlist.json")
    watch_page.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    watch_page.add_argument("--out", default="data/watch")
    watch_page.add_argument("--holdings", default="data/holdings/holdings.json", help="Holdings file (personal, not in git)")
    watch_page.add_argument("--broker", default="data", help="Folder of the broker's order CSV files (not in git)")
    watch_page.add_argument("--funds", default="data/holdings/funds.json", help="Buying power entered with holdings funds")
    watch_page.add_argument("--fill", action="store_true",
                            help="First drop ended entries and fill the watchlist to max_entries from the day's top 20 "
                                 "and its reserve (stockpilot.watch_fill)")
    watch_page.add_argument("--publish", action="store_true",
                            help="Also copy it into the doc named in data/watch/doc.json (claude -p with Claude Docs)")
    overnight = commands.add_parser("us-overnight", help="How each TSE sector followed last night's S&P 500 (seen data)")
    overnight.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    overnight.add_argument("--supply", default="data/supply")
    overnight.add_argument("--out", default="docs/analysis/us-overnight")
    overnight.add_argument("--last", type=date.fromisoformat, help="Last Tokyo session to use")
    overnight.add_argument("--refresh", action="store_true", help="Download SPX_History.csv again")
    mini = commands.add_parser("mini-swing", help="Replay the mini swing and the limit-buy day trade (mini-swing-v1)")
    mini.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    mini.add_argument("--out", default="docs/analysis/mini-swing")
    mini.add_argument("--version", default="v1", choices=("v1", "v1.1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v10-days", "v11", "v12", "v13", "f1"),
                      help="v1.1: the +3%%/-5%%/3rd-session plan as actually ordered (protocol-v1.1.md); "
                           "v2: a buy limit above a lower wick and leaving out reported short positions (protocol-v2.md); "
                           "v3: leaving out stocks whose results are expected while held (protocol-v3.md); "
                           "v4: only the stocks of the five strongest sectors (protocol-v4.md); "
                           "v7: ordering by RSI or MACD and a buy limit from the ATR (protocol-v7.md); "
                           "v8: the candidate screen's score, value and past fall rate (protocol-v8.md); "
                           "v9: what happened after the limit filled, on minute bars (protocol-v9.md); "
                           "v10: do the sell prices named by their reach keep it (protocol-v10.md); "
                           "v10-days: the same sell prices when held 2, 3 and 5 sessions (seen data, reach-days.json); "
                           "v11: the limit buys after a US night and after results (protocol-v11.md); "
                           "v12: the limit buys on Bank of Japan and US release days (protocol-v12.md); "
                           "v13: limits placed from the open and from the gap last night's US points to (protocol-v13.md); "
                           "f1: the forward check of the smallest-gap order (protocol-f1.md), writes scorecard.json")
    mini.add_argument("--supply", default="data/supply", help="v2 and later: margin and short-selling cache (not in git)")
    swing_parser = commands.add_parser("swing", help="Replay the swing setups over every TSE common stock")
    swing_parser.add_argument("swing_step", choices=("fetch", "run"))
    swing_parser.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    swing_parser.add_argument("--out", default="docs/analysis/swing-setups")
    swing_parser.add_argument("--start", type=date.fromisoformat, default=date(2021, 12, 1))
    swing_parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 11, 30))
    swing_parser.add_argument("--backfill", action="store_true",
                              help="Also request missing sessions before the cache's last day (after a plan upgrade)")
    exits = commands.add_parser("exit-rules", help="Replay sell rules and the regime condition on past screen picks")
    exits.add_argument("--backtest", default="docs/analysis/candidate-screen/backtest-v2.json")
    exits.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    exits.add_argument("--out", help="Result JSON (default: docs/analysis/exit-rules/results[-v1.1].json)")
    exits.add_argument("--version", choices=("v1", "v1.1"), default="v1.1")
    exits.add_argument("--fins", default="data/supply/fins_summary", help="Cached financial summaries (v1.1 dividends)")
    exits.add_argument("--no-successors", action="store_true", help="v1.1 sensitivity: cash out delisted issues")
    revision = commands.add_parser("revision-exit", help="Sell after a large operating-profit forecast cut (unused period)")
    revision.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    revision.add_argument("--fins", default="data/supply/fins_summary")
    revision.add_argument("--out", default="docs/analysis/revision-exit/results.json")
    plan = commands.add_parser("plan-test", help="The traded plan (v2 top 20, +10/-8/20 sessions) against the TOPIX ETF")
    plan.add_argument("plan_step", choices=("history", "forward"))
    plan.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    plan.add_argument("--fins", default="data/supply/fins_summary")
    plan.add_argument("--root", default="records/screen-ledger", help="forward: frozen rankings")
    plan.add_argument("--raw", default="data/screen-ledger", help="forward: raw inputs of the rankings")
    plan.add_argument("--out", help="Result JSON (history: docs/analysis/plan-test/results.json, "
                                    "forward: records/plan-test/scorecard.json)")
    supply_parser = commands.add_parser("supply-data", help="Cache margin, short-selling and earnings rows per session")
    supply_parser.add_argument("--data", default="data/supply", help="Cache folder (not in git)")
    supply_parser.add_argument("--bars", default="data/swing", help="Daily-bar cache whose sessions are used")
    supply_parser.add_argument("--start", type=date.fromisoformat)
    supply_parser.add_argument("--end", type=date.fromisoformat)
    supply_parser.add_argument("--kinds", default="margin,short_ratio,short_positions,fins_summary")
    swing_ledger = commands.add_parser("swing-ledger", help="Freeze or score the daily swing-setup signals")
    swing_ledger.add_argument("ledger_step", choices=("record", "score"))
    swing_ledger.add_argument("--root", default="records/swing-ledger", help="Folder for the signal files (records repo)")
    swing_ledger.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    swing_ledger.add_argument("--date", type=date.fromisoformat, help="Decision date (default: today in JST)")
    live = commands.add_parser("live-prices", help="Write (and copy into the doc) the tab of the price now against the limit")
    live.add_argument("--date", type=date.fromisoformat, help="Session day (default: today in JST)")
    live.add_argument("--out", default="data/watch", help="Folder of the watchlist page (not in git)")
    live.add_argument("--publish", action="store_true", help="Copy it into the doc's tab named in doc.json")
    long_record = commands.add_parser("long-record", help="Record long-term stocks and set them against the TOPIX ETF")
    long_record.add_argument("step", choices=("add", "sell", "report"))
    long_record.add_argument("--code", help="Stock code (4 or 5 digits)")
    long_record.add_argument("--name", help="Stock name (add)")
    long_record.add_argument("--date", type=date.fromisoformat, help="Day bought or sold; for report the day (default: today in JST)")
    long_record.add_argument("--price", type=float, help="Price per share paid or received")
    long_record.add_argument("--shares", type=int, help="Shares bought (add)")
    long_record.add_argument("--reason", default="", help="Why it was bought (add)")
    long_record.add_argument("--record", default="data/longterm/record.json", help="The record (not in git)")
    long_record.add_argument("--out", default="data/watch", help="Folder of the tab's page (not in git)")
    long_record.add_argument("--publish", action="store_true", help="Copy the report into the doc's tab named in doc.json")
    etf = commands.add_parser("etf-plan", help="The ETF plan: this month's buys and what is held (report), or record a buy")
    etf.add_argument("step", choices=("buy", "report"))
    etf.add_argument("--code", help="ETF code (4 or 5 digits, buy)")
    etf.add_argument("--date", type=date.fromisoformat, help="Day bought; for report the day (default: today in JST)")
    etf.add_argument("--units", type=int, help="Units bought (buy)")
    etf.add_argument("--price", type=float, help="Price per unit paid (buy)")
    etf.add_argument("--plan", default="data/etf/plan.json", help="The plan and its purchases (not in git)")
    etf.add_argument("--out", default="data/watch", help="Folder of the tab's page (not in git)")
    etf.add_argument("--publish", action="store_true", help="Copy the report into the doc's tab named in doc.json")
    close = commands.add_parser("close-picks", help="Write (and copy into the doc) the tab of the stocks to buy at the close")
    close.add_argument("--date", type=date.fromisoformat, help="Session day (default: today in JST)")
    close.add_argument("--out", default="data/watch", help="Folder of the watchlist page (not in git)")
    close.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    close.add_argument("--publish", action="store_true", help="Copy it into the doc's tab named in doc.json")
    regime_page = commands.add_parser("regime-page", help="Write (and copy into the doc) the morning's market type tab")
    regime_page.add_argument("--date", type=date.fromisoformat, help="Session day (default: today in JST)")
    regime_page.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    regime_page.add_argument("--supply", default="data/supply", help="Cache of earnings disclosures (not in git)")
    regime_page.add_argument("--watchlist", default="data/holdings/watchlist.json")
    regime_page.add_argument("--out", default="data/watch")
    regime_page.add_argument("--publish", action="store_true", help="Copy it into the doc's tab named in doc.json")
    us_drop = commands.add_parser("us-drop", help="Freeze or score idea 1 of the second screen (US-wide drop mornings)")
    us_drop.add_argument("ledger_step", choices=("record", "score"))
    us_drop.add_argument("--root", default="records/us-drop-ledger", help="Folder for the day files (records repo)")
    us_drop.add_argument("--data", default="data/swing", help="Cache of daily bars (not in git)")
    us_drop.add_argument("--date", type=date.fromisoformat, help="Session day (default: today in JST)")
    args = parser.parse_args()

    api_key = os.environ.get("JQUANTS_API_KEY", "").strip()
    if args.command == "swing-ledger":
        from . import swing_ledger as signals

        try:
            if args.ledger_step == "score":
                report = signals.score(args.data, args.root)
                Path(args.root).mkdir(parents=True, exist_ok=True)
                Path(args.root, "scorecard.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
                return write_result({k: v for k, v in report.items() if k != "setups"} | {
                    "setups": {s: dict(closed=v["closed"], open=v["open"], mean_pct=v["return"]["mean_pct"])
                               for s, v in report.get("setups", {}).items()}})
            if not api_key:
                parser.error("JQUANTS_API_KEY must be set")
            now = datetime.now(JAPAN.timezone)
            ledger = signals.record(JQuantsMarketData(api_key, retry_rate_limits=True), args.data, args.root,
                                    args.date or now.date(), now)
            return write_result(dict(date=ledger["date"], late=ledger["late"], eligible=ledger["eligible"],
                                     topix_above_sma200=ledger["topix_above_sma200"],
                                     signals={s: len(v) for s, v in ledger["signals"].items()}))
        except (OSError, ValueError, KeyError, MarketDataError) as err:
            swing_ledger.exit(1, f"swing-ledger: {err}\n")
    if args.command == "long-record":
        from . import long_record as lr
        from .watch_publish import publish_long

        day = args.date or datetime.now(JAPAN.timezone).date()
        try:
            if args.step == "report":
                out = lr.make(day, args.record, args.out, candidates_path="data/longterm/candidates.json")
                result = dict(path=str(out))
                if args.publish:
                    result["published"] = publish_long(".", day, print)
                    if not result["published"]:
                        write_result(result)
                        return 1
                return write_result(result)
            if not (args.code and args.price and args.date):
                long_record.exit(1, "long-record: --code, --date and --price are required\n")
            record = lr.load(args.record)
            if args.step == "add":
                entry = lr.add(record, args.code, args.name or args.code, args.date, args.price, args.shares or 0,
                               args.reason)
            else:
                entry = lr.sell(record, args.code, args.date, args.price)
            lr.save(args.record, record)
            return write_result(entry)
        except ValueError as err:
            long_record.exit(1, f"long-record: {err}\n")
    if args.command == "etf-plan":
        from . import etf_plan
        from .watch_publish import publish_etf

        day = args.date or datetime.now(JAPAN.timezone).date()
        try:
            if args.step == "report":
                result = dict(path=str(etf_plan.make(day, args.plan, args.out)))
                if args.publish:
                    result["published"] = publish_etf(".", day, print)
                    if not result["published"]:
                        write_result(result)
                        return 1
                return write_result(result)
            if not (args.code and args.date and args.units and args.price):
                etf.exit(1, "etf-plan: --code, --date, --units and --price are required\n")
            plan = etf_plan.load(args.plan)
            entry = etf_plan.buy(plan, args.code, args.date, args.units, args.price)
            etf_plan.save(args.plan, plan)
            return write_result(entry)
        except (OSError, ValueError) as err:
            etf.exit(1, f"etf-plan: {err}\n")
    if args.command == "close-picks":
        from . import close_picks
        from .watch_publish import publish_close

        now = datetime.now(JAPAN.timezone)
        day = args.date or now.date()
        out, read = close_picks.make(day, now, args.out, swing_root=args.data)
        if out is None:
            close.exit(1, "close-picks: no page with limits before this day\n")
        result = dict(path=str(out), prices=read)
        if args.publish and read:
            result["published"] = publish_close(".", day, print)
            if not result["published"]:
                write_result(result)
                return 1
        return write_result(result)
    if args.command == "live-prices":
        from . import live_prices
        from .watch_publish import publish_live

        now = datetime.now(JAPAN.timezone)
        day = args.date or now.date()
        out, read = live_prices.make(day, now, args.out)
        if out is None:
            live.exit(1, "live-prices: no page with limits before this day\n")
        result = dict(path=str(out), prices=read)
        if args.publish and read:  # no price of today yet (before about 9:20, a holiday): the tab is left as it is
            result["published"] = publish_live(".", day, print)
            if not result["published"]:
                write_result(result)
                return 1
        return write_result(result)
    if args.command == "regime-page":
        from . import regime_today
        from .market_view import cboe_series
        from .us_overnight import download
        from .watch_publish import publish_regime

        now = datetime.now(JAPAN.timezone)
        day = args.date or now.date()
        try:
            out, regime, provisional = regime_today.make(day, now, args.data, args.supply, args.watchlist, args.out,
                                                         download, cboe_series)
        except (OSError, ValueError, KeyError) as err:
            regime_page.exit(1, f"regime-page: {err}\n")
        result = dict(path=str(out), regime=regime, provisional=provisional)
        if args.publish:
            result["published"] = publish_regime(".", day, print)
            if not result["published"]:
                write_result(result)
                return 1
        return write_result(result)
    if args.command == "us-drop":
        from . import us_drop_ledger as drop
        from .market_view import cboe_series
        from .us_overnight import download

        try:
            if args.ledger_step == "score":
                report = drop.score(args.data, args.root)
                publish(Path(args.root) / "scorecard.json", json.dumps(report, ensure_ascii=False, indent=1) + "\n")
                return write_result({k: v for k, v in report.items() if k != "days"})
            now = datetime.now(JAPAN.timezone)
            ledger = drop.record(args.data, args.root, args.date or now.date(), now, download, cboe_series)
            if ledger is None:
                return write_result(dict(waiting="米国の終値がまだ出ていません"))
            return write_result(dict(date=ledger["date"], signal=ledger["signal"], stocks=len(ledger["stocks"]),
                                     us=ledger.get("us"), reason=ledger.get("reason")))
        except (OSError, ValueError, KeyError) as err:
            us_drop.exit(1, f"us-drop: {err}\n")
    if args.command == "supply-data":
        from . import supply_data

        if not api_key:
            parser.error("JQUANTS_API_KEY must be set")
        sessions = supply_data.sessions_from(args.bars, args.start, args.end)
        made = supply_data.fetch(JQuantsMarketData(api_key, retry_rate_limits=True), args.data, sessions,
                                 tuple(k for k in args.kinds.split(",") if k), log=lambda m: print(m, file=sys.stderr))
        return write_result(dict(sessions=len(sessions), requests=made))
    if args.command == "swing":
        from . import swing, swing_data

        if args.swing_step == "fetch":
            if not api_key:
                parser.error("JQUANTS_API_KEY must be set")
            source = JQuantsMarketData(api_key, retry_rate_limits=True)
            return write_result(dict(sessions=swing_data.fetch(source, args.data, args.start, args.end,
                                                               log=lambda m: print(m, file=sys.stderr),
                                                               backfill=args.backfill)))
        report = swing.run(args.data, args.out)
        return write_result({s: dict(trades=v["trades"], mean_pct=v["return"]["mean_pct"], adopted=v["adopted"])
                             for s, v in report["setups"].items()})
    if args.command == "revision-exit":
        from . import revision_exit

        report = revision_exit.run(args.data, args.fins)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return write_result({k: v for k, v in report.items() if k != "events"})
    if args.command == "plan-test":
        from . import plan_test

        if args.plan_step == "history":
            if not api_key:
                parser.error("JQUANTS_API_KEY must be set")
            report = plan_test.history(JQuantsMarketData(api_key, retry_rate_limits=True), args.data, args.fins)
            out = Path(args.out or "docs/analysis/plan-test/results.json")
        else:
            report = plan_test.forward(args.root, args.raw, args.data, args.fins)
            out = Path(args.out or "records/plan-test/scorecard.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        body = {k: v for k, v in report.items() if k != "rows"}
        rows = ",\n  ".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in report["rows"])
        out.write_text(json.dumps(body, ensure_ascii=False, indent=1)[:-2] + ',\n "rows": [\n  ' + rows + "\n ]\n}\n",
                       encoding="utf-8")
        return write_result(body)
    if args.command == "watch-page":
        from . import watch_page as page

        from .earnings_dates import Dates
        from .evidence import download

        day = args.date or datetime.now(JAPAN.timezone).date()
        key = (os.environ.get("JQUANTS_API_KEY") or "").strip()
        dates = Dates(JQuantsMarketData(key), day, lambda text: print(text, file=sys.stderr)) if key else None
        if args.fill:
            from . import watch_fill

            added, removed = watch_fill.run(args.reports, args.watchlist, args.data, day, dates=dates)
            for e in removed:
                print(f"監視をやめた：{e.name}（{e.code[:4]}）{e.removed_reason}")
            for e in added:
                print(f"監視に追加：{e.name}（{e.code[:4]}）{e.reasons[0]}")
        following = sessions = None
        try:  # the sessions for the sell deadlines, from the oldest purchase on; the page is made without them when unavailable
            from . import holdings as book

            bought = [p.bought_on for p in book.load(args.holdings)[1] if p.sold_on is None] if Path(args.holdings).exists() else []
            first = min([day, *bought])
            calendar = JQuantsMarketData(os.environ["JQUANTS_API_KEY"].strip()).calendar(first, day + timedelta(days=40))
            sessions = sorted(d for d, trading in calendar.items() if trading)
            following = [d for d in sessions if d > day]
        except Exception as err:  # noqa: BLE001 - optional
            print(f"取引日の取得に失敗（売りの期限は書かない）：{err}", file=sys.stderr)
        path = page.make(args.reports, args.watchlist, args.data, day, args.out, next_sessions=following, dates=dates,
                         holdings_path=args.holdings, broker_dir=args.broker, funds_path=args.funds, sessions=sessions,
                         fetch=download)
        print(path.read_text(encoding="utf-8"))
        if args.publish:
            from . import watch_publish

            if not watch_publish.publish(".", day, print):
                print("ページの更新に失敗しました", file=sys.stderr)
                return 1
        return 0
    if args.command == "trades":
        from . import trade_log
        from . import watchlist as watch

        rules = watch.load(args.watchlist)[0] if Path(args.watchlist).exists() else dict(watch.DEFAULT_RULES)
        result = trade_log.summary(args.folder, rules.get("max_shares"), rules.get("max_yen"))
        path = trade_log.write(result, args.out)
        print("\n".join(trade_log.lines(result)))
        print(f"\n{path}")
        return 0
    if args.command == "us-overnight":
        from . import us_overnight

        result = us_overnight.run(args.data, args.supply, args.out, args.last, args.refresh)
        print(json.dumps(result["market"], ensure_ascii=False, indent=1))
        return 0
    if args.command == "mini-swing":
        from . import mini_swing

        if args.version == "v1.1":
            result = mini_swing.run_v11(args.data, args.out)
            return write_result(result["verdicts"])
        if args.version == "f1":
            result = mini_swing.run_f1(args.data, args.out, args.supply)
            return write_result({k: result[k] for k in ("data_through", "buy_days", "complete", "verdict")})
        if args.version == "v13":
            from . import open_limits

            return write_result(open_limits.run(args.data, args.out, args.supply)["verdicts"])
        if args.version == "v12":
            from . import announce_days

            return write_result(announce_days.run(args.data, args.out, args.supply)["verdicts"])
        if args.version == "v11":
            from . import event_days

            return write_result(event_days.run(args.data, args.out, args.supply)["verdicts"])
        if args.version == "v10":
            from . import minute_reach

            return write_result(minute_reach.run(args.data, args.out, args.supply)["verdicts"])
        if args.version == "v10-days":
            from . import minute_reach

            return write_result(minute_reach.run_days(args.data, args.out, args.supply)["results"])
        if args.version == "v9":
            from . import minute_swing

            return write_result(minute_swing.run(args.data, args.out, args.supply)["verdicts"])
        if args.version == "v8":
            from . import score_swing

            key = os.environ.get("JQUANTS_API_KEY")
            api = JQuantsMarketData(key, retry_rate_limits=True) if key else None
            return write_result(score_swing.run(args.data, args.out, args.supply, api=api)["verdicts"])
        if args.version == "v7":
            result = mini_swing.run_v7(args.data, args.out, args.supply)
            return write_result(result["verdicts"])
        if args.version == "v6":
            result = mini_swing.run_v6(args.data, args.out, args.supply)
            return write_result(result["verdicts"])
        if args.version == "v5":
            result = mini_swing.run_v5(args.data, args.out, args.supply)
            return write_result(result["verdicts"])
        if args.version == "v4":
            result = mini_swing.run_v4(args.data, args.out, args.supply)
            return write_result(result["verdicts"])
        if args.version == "v3":
            result = mini_swing.run_v3(args.data, args.out, args.supply)
            return write_result(result["verdicts"])
        if args.version == "v2":
            result = mini_swing.run_v2(args.data, args.out, args.supply)
            return write_result(result["verdicts"])
        result = mini_swing.run(args.data, args.out)
        return write_result(result["chosen"])
    if args.command == "exit-rules":
        from . import exit_rules

        extra = {}
        if api_key:  # the cache's TOPIX starts 2021-12; the first 200-session average needs earlier closes
            source = JQuantsMarketData(api_key, retry_rate_limits=True)
            rows = source.records("/indices/bars/daily/topix", {"from": "2021-01-01", "to": "2021-12-31"})
            extra = {date.fromisoformat(r["Date"]): (float(r["O"]), float(r["C"])) for r in rows}
        if args.version == "v1":
            backtest, sessions, bars, topix = exit_rules.load_inputs(args.backtest, args.data, extra)
            report = exit_rules.run(backtest, sessions, bars, topix)
            out = args.out or "docs/analysis/exit-rules/results.json"
        else:
            (backtest, sessions, bars, topix, successors, dividends, estimated,
             etf_events) = exit_rules.load_inputs_v11(args.backtest, args.data, args.fins, extra,
                                                     "docs/analysis/exit-rules/successors.json")
            report = exit_rules.run_v11(backtest, sessions, bars, topix, successors, dividends, etf_events,
                                        connect=not args.no_successors)
            report["dividend_forecast_ex_dates"] = sum(len(v) for v in estimated.values())
            out = args.out or ("docs/analysis/exit-rules/results-v1.1"
                               + ("-cash-out" if args.no_successors else "") + ".json")
        report["topix_source"] = "J-Quants /indices/bars/daily/topix（2021年はこの実行で取得、以降は data/swing/topix.json）"
        Path(out).write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return write_result(report["summary"])
    if args.command == "holdings":
        from . import holdings as book

        try:
            path = Path(args.file)
            rules, positions = book.load(path) if path.exists() else (dict(book.DEFAULT_RULES), [])
            day = args.date or datetime.now(JAPAN.timezone).date()
            if args.holdings_step == "show":
                return write_result(dict(rules=rules, positions=[p.to_json() for p in positions]))
            if args.holdings_step == "funds":
                from . import order_plan

                if (args.buying_power is None) == (args.cash is None) or args.open_buys is None:
                    parser.error("funds needs --open-buys and one of --buying-power and --cash")
                if args.cash is not None and args.cash != int(args.cash):
                    parser.error("--cash must be whole yen")
                basis = "cash" if args.buying_power is None else "buying_power"
                funds = order_plan.check_funds(args.at or datetime.now(JAPAN.timezone),
                                               int(args.cash) if basis == "cash" else args.buying_power, basis,
                                               args.open_buys, args.open_buys_yen)
                from . import trade_log

                recorded = funds["at"].astimezone(JAPAN.timezone)
                if recorded.hour >= 9 and recorded.time() < order_plan.CLOSE:
                    orders, _ = trade_log.load(args.broker)
                    funds["purchases"] = order_plan.purchase_snapshot(orders, positions, recorded.date())
                order_plan.save_funds(args.funds, funds)
                return write_result(dict(funds, at=funds["at"].isoformat()))
            if args.holdings_step == "preopen":
                if not api_key:
                    parser.error("JQUANTS_API_KEY must be set")
                from .evidence import download
                from .market_web import search
                from . import held_today, trade_log

                open_now = [p for p in positions if p.sold_on is None]
                first = min([day - timedelta(days=14), *[p.bought_on for p in open_now]])
                calendar = JQuantsMarketData(api_key, retry_rate_limits=True).calendar(first, day + timedelta(days=40))
                earlier = sorted(d for d, trading in calendar.items() if trading and d < day)
                if not earlier:
                    parser.error("no session before --date in the calendar")
                orders, files = trade_log.load(args.broker)
                cards = held_today.cards(open_now, day, sorted(d for d, trading in calendar.items() if trading), orders,
                                         max((trade_log.file_day(f) for f in files), default=None))
                print("\n".join(book.preopen(args.reports, day, datetime.now(JAPAN.timezone), download, earlier[-1],
                                             search=search, held=cards)))
                return 0
            if args.holdings_step == "disclosures":
                from . import morning_news
                from .evidence import download

                saved = morning_news.check(args.reports, args.watchlist, datetime.now(JAPAN.timezone), download,
                                           holdings_path=path, broker_dir=args.broker)
                print("\n".join(morning_news.lines(saved)))
                return 0 if saved["status"] == "ok" else 1
            if args.holdings_step == "alerts":
                print("\n".join(book.pending_alerts(args.reports)))
                return 0
            if args.holdings_step == "precheck":
                from . import buy_check
                from . import watchlist as watch

                if not args.code or not args.shares or args.price is None or args.cash is None:
                    parser.error("precheck needs --code, --shares, --price and --cash")
                code = book.code5(args.code)
                watch_rules, entries = watch.load(args.watchlist) if Path(args.watchlist).exists() else \
                    (dict(watch.DEFAULT_RULES), [])
                entry = next((e for e in entries if e.code == code and e.removed_on is None), None)
                status = None
                if entry is not None:
                    reports = sorted(Path(args.reports).glob("????-??-??.json"))
                    saved = json.loads(reports[-1].read_text(encoding="utf-8")) if reports else {}
                    status = next((r["status"] for r in (saved.get("watchlist") or {}).get("entries", [])
                                   if r["code"] == code), "unknown")
                stop = args.stop_pct if args.stop_pct is not None else (entry.plan["stop_pct"] if entry else -8.0)
                held, valued_on, missing = buy_check.latest_values(
                    args.reports, [p for p in positions if p.sold_on is None])
                result = buy_check.check(code, args.name or (entry.name if entry else None), args.shares, args.price,
                                         args.cash, held, stop, watch_rules, status,
                                         max_loss_yen=entry.max_loss_yen if entry else None,
                                         stop_order=bool(entry and entry.plan.get("stop_order")))
                print("\n".join(buy_check.lines(result, valued_on, missing)))
                return 0
            if args.holdings_step == "top20":
                from . import candidates, daily_picks
                from . import watchlist as watch

                if not api_key:
                    parser.error("JQUANTS_API_KEY must be set")
                watch_rules = watch.load(args.watchlist)[0] if Path(args.watchlist).exists() else dict(watch.DEFAULT_RULES)
                limit = Decimal(str(watch_rules["max_yen"])) if watch_rules.get("max_yen") else None
                rules = candidates.v2_rules(max_lot_cost_yen=limit, top=daily_picks.TOP, max_per_sector=2)
                day = args.date or datetime.now(JAPAN.timezone).date()
                source = JQuantsMarketData(api_key, retry_rate_limits=True)
                screen, short = candidates.run_screen(source, day, rules), None
                if screen.get("status") == "completed":
                    try:
                        totals = daily_picks.short_totals(source, candidates.recent_sessions(source, day), day)
                        screen, short = daily_picks.leave_out_short_sellers(screen, totals, rules)
                    except Exception as err:  # e.g. the plan no longer covers short selling: keep the screen as is
                        short = dict(rule=daily_picks.SHORT_RULE, status="missing", reason=str(err))
                body = daily_picks.save(args.reports, day, screen, short)
                print(f"{daily_picks.path(args.reports, day)}：{len(body['entries'])}銘柄")
                return 0
            if args.holdings_step == "check":
                if not api_key:
                    parser.error("JQUANTS_API_KEY must be set")
                from .evidence import download
                report = book.check(JQuantsMarketData(api_key, retry_rate_limits=True), path, args.reports, day,
                                    datetime.now(JAPAN.timezone), download, watchlist_path=args.watchlist)
                print("\n".join(book.summary_lines(report)))
                return 0
            if not args.code:
                parser.error("--code is required")
            code = book.code5(args.code)
            plan = dict(target_pct=args.target_pct, stop_pct=args.stop_pct, max_sessions=args.max_sessions,
                        target_limit=True if args.target_limit else None,
                        stop_order=True if args.stop_order else None,
                        exit_close=True if args.exit_at_close else None)
            if args.holdings_step in ("add", "plan"):
                exit_plan_error(parser, args)
            if args.holdings_step == "add":
                if not args.shares:
                    parser.error("--shares is required")
                positions.append(book.Position.from_json(dict(
                    code=code, shares=args.shares, bought_on=str(day),
                    price=None if args.price is None else str(args.price), name=args.name,
                    reasons=args.reason, breaks=args.breaks, plan=plan | dict(set_on=str(day)))))
            elif args.holdings_step == "plan":
                matches = book.open_positions(positions, code, args.bought_on)
                if matches[0].plan:
                    raise ValueError(f"{code}: 売りの条件は決めた後に変えません（{matches[0].plan}）")
                matches[0].plan = book.check_plan(code, plan | dict(set_on=str(day)))
            else:
                matches = book.open_positions(positions, code, args.bought_on)
                if args.price is None or args.price <= 0:
                    parser.error("--price is required")
                if args.holdings_step == "fill":
                    matches[0].price = args.price
                else:
                    matches[0].sold_on, matches[0].sold_price = day, args.price
            book.save(path, rules, positions)
            return write_result(dict(rules=rules, positions=[p.to_json() for p in positions]))
        except (OSError, ValueError, KeyError, MarketDataError) as err:
            parser.exit(1, f"holdings: {err}\n")
    if args.command == "account":
        from . import account_book as acct

        try:
            entries, flows = acct.load(args.file)
            day = args.date or datetime.now(JAPAN.timezone).date()
            if args.account_step == "record":
                if args.total is None or args.cash is None:
                    parser.error("record needs --total and --cash")
                acct.save(args.file, acct.record(entries, acct.Entry(day, args.total, args.cash)), flows)
            elif args.account_step == "flow":
                if args.yen is None:
                    parser.error("flow needs --yen (deposit positive, withdrawal negative)")
                acct.save(args.file, entries, acct.add_flow(flows, acct.Flow(day, args.yen, args.note)))
            elif args.account_step == "report":
                if not api_key:
                    parser.error("JQUANTS_API_KEY must be set")
                from . import etf

                source = JQuantsMarketData(api_key, retry_rate_limits=True)
                sessions = [] if not entries else sorted(
                    d for d, trading in source.calendar(entries[0].day - timedelta(days=14), entries[-1].day).items()
                    if trading)
                closes = {}

                def etf_close(on):
                    if on not in closes:
                        closes[on] = source.price_snapshot(on)[etf.CODE].adjusted_close
                    return closes[on]

                print("\n".join(acct.lines(acct.report(entries, flows, sessions, etf_close))))
                return 0
            entries, flows = acct.load(args.file)
            return write_result(dict(entries=[dict(date=str(e.day), total_yen=int(e.total_yen), cash_yen=int(e.cash_yen))
                                              for e in entries],
                                     flows=[dict(date=str(f.day), yen=int(f.yen), note=f.note) for f in flows]))
        except (OSError, ValueError, KeyError, MarketDataError) as err:
            parser.exit(1, f"account: {err}\n")
    if args.command == "watchlist":
        from . import watchlist as watch

        try:
            rules, entries = watch.load(args.file)
            day = args.date or datetime.now(JAPAN.timezone).date()
            if args.watch_step != "show":
                if not args.code:
                    parser.error("--code is required")
                code = watch.code5(args.code)
                if args.watch_step == "add":
                    buy = dict(at_or_below=args.buy_at_or_below, at_or_above=args.buy_at_or_above,
                               above_sma=args.above_sma, below_sma=args.below_sma, not_before=args.not_before)
                    cancel = dict(below=args.cancel_below, until=args.until)
                    exit_plan_error(parser, args)
                    plan = dict(target_pct=args.target_pct, stop_pct=args.stop_pct, max_sessions=args.max_sessions,
                        target_limit=True if args.target_limit else None,
                        stop_order=True if args.stop_order else None,
                        exit_close=True if args.exit_at_close else None)
                    buy, cancel, plan = watch.check_terms(code, buy, cancel, plan, args.max_loss_yen)
                    entries = watch.add(rules, entries, watch.Entry(
                        code, day, buy, cancel, plan | dict(set_on=str(day)), args.name, args.reason, args.breaks,
                        args.max_loss_yen, args.note))
                else:
                    if not args.reason:
                        parser.error("--reason is required: say why the watch ends")
                    entries = watch.remove(entries, code, day, "・".join(args.reason))
                watch.save(args.file, rules, entries)
            return write_result(dict(rules=rules, entries=[e.to_json() for e in entries]))
        except (OSError, ValueError, KeyError) as err:
            parser.exit(1, f"watchlist: {err}\n")
    if args.command == "screen-ledger":
        from . import screen_ledger as ranking

        if not api_key:
            parser.error("JQUANTS_API_KEY must be set")
        now = datetime.now(JAPAN.timezone)
        day = args.date or now.date()
        try:
            if args.ledger_step == "verify":
                ok = ranking.verify(args.root, args.data, day)
                write_result(dict(date=str(day), replay_matches=ok))
                return int(not ok)
            source = JQuantsMarketData(api_key, retry_rate_limits=True)
            if args.ledger_step == "record":
                if (Path(args.root) / f"{day}.json").exists():
                    raise ValueError(f"{day} は記録済みです。固定した順位は上書きしません")
                ledger, raw = ranking.record(source, day, now)
                target, raw_path = ranking.write_day(args.root, args.data, ledger, raw)
                return write_result(dict(written=str(target), raw=str(raw_path), raw_sha256=ledger["raw_sha256"],
                                         eligible=ledger["eligible"], late=ledger["late"], top=ledger["top"]))
            report = ranking.score(source, args.root, day, data=args.data, fins_root=args.fins)
            Path(args.root, "scorecard.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
            return write_result(dict(scored_through=report["scored_through"], days=report["days"],
                                     summary=report["summary"], v2_rebuild=report["v2_rebuild"],
                                     regime_rule_g={k: v for k, v in report["regime_rule_g"].items()}))
        except (OSError, ValueError, KeyError, MarketDataError) as err:
            screen_ledger.exit(1, f"screen-ledger: {err}\n")
    if args.command in ("screen", "screen-backtest"):
        from . import candidates

        if not api_key:
            parser.error("JQUANTS_API_KEY must be set")
        limit = args.max_lot_yen or None
        try:
            source = JQuantsMarketData(api_key, retry_rate_limits=True)
            make = candidates.v2_rules if args.rule == "v2" else candidates.ScreenRules
            if args.command == "screen":
                markets = tuple(dict.fromkeys(candidates.MARKETS[m] for m in args.market)) if args.market else None
                rules = make(min_turnover_yen=args.min_turnover_yen, max_lot_cost_yen=limit,
                             top=args.top, max_per_sector=args.max_per_sector, markets=markets)
                day = args.date or datetime.now(JAPAN.timezone).date()
                report = candidates.run_screen(source, day, rules)
                if args.code and report.get("status") == "completed":
                    report["requested"] = candidates.lookup(report, args.code)
                for key in ("eligible_codes", "scored", "dropped"):
                    report.pop(key, None)
                write_result(report)
                return int(report["status"] not in ("completed", "no_candidates"))
            rules = make(max_lot_cost_yen=limit, top=args.top)
            return write_result(candidates.backtest(source, args.start, args.end, rules, step=args.step))
        except (ValueError, StopIteration, MarketDataError) as err:
            json.dump({"status": "data_error", "reason": str(err)}, sys.stdout, ensure_ascii=False)
            print()
            return 1
    if args.command == "forward":
        from decimal import InvalidOperation
        from . import forward as ledger

        if not api_key:
            parser.error("JQUANTS_API_KEY must be set")
        now = datetime.now(JAPAN.timezone)
        day = args.date or now.date()
        root = Path(args.root)
        try:
            source = JQuantsMarketData(api_key, retry_rate_limits=True)
            if args.forward_step == "prepare":
                target = root / "ledger" / str(day) / "input.json"
                if target.exists():
                    raise ValueError(f"{target} は作成済みです。固定した入力は上書きしません")
                materials_path = root / "materials.json"
                materials = ledger.read(materials_path) if materials_path.exists() else {}
                report = ledger.prepare(source, ledger.read(root / "config.json"), materials, day, now)
                ledger.write(target, report, exclusive=True)
                return write_result(dict(written=str(target), input_sha256=report["input_sha256"]))
            if args.forward_step == "context":
                folder = root / "ledger" / str(day)
                target = folder / "context.json"
                if target.exists():
                    raise ValueError(f"{target} は作成済みです。固定した予定は上書きしません")
                if not (folder / "input.json").exists():
                    raise ValueError(f"{day} の input.json がありません。先に prepare を実行してください")
                report = ledger.context(source, ledger.read(folder / "input.json"), day, now)
                ledger.write(target, report, exclusive=True)
                return write_result(dict(written=str(target), events=[
                    f"{e['sessions_until']}: {e['name']}" for e in report["calendar"]["events"]],
                    unchecked=report["calendar"]["unchecked"]))
            if args.forward_step == "commit":
                report = ledger.commit_day(source, root, day, lambda: datetime.now(JAPAN.timezone), args.ai_missing)
                target = root / "ledger" / str(day) / "decision.json"
                return write_result(dict(written=str(target), execution_date=report["execution_date"],
                                         ai_missing=report["ai_missing"],
                                         actions={k: v["actions"] for k, v in report["strategies"].items()}))
            snapshot = {}
            shared_from = ledger.SHARED_FROM.get(ledger.root_version(root))
            report = ledger.score(source, root, day, require_git=True, snapshot=snapshot,
                                  source_root=root.parent / shared_from if shared_from else None)
            # Both files go beside the ledger's real folder (records/<root>/, through the ledger link). The market
            # data is written once under the hash of its bytes (never replaced), then the scorecard names that file,
            # so two runs at once or a stop in between never pair a scorecard with another run's data.
            home = (root / "ledger").resolve().parent
            text = json.dumps(snapshot, default=str, ensure_ascii=False, indent=2) + "\n"
            market_sha = ledger.sha256(text.encode("utf-8")).hexdigest()
            market_path = home / "scores" / f"market-{market_sha[:16]}.json"
            if not market_path.exists():
                publish(market_path, text, exclusive=True)
            elif ledger.sha256(market_path.read_bytes()).hexdigest() != market_sha:
                raise ValueError(f"{market_path} の内容が名前のハッシュと一致しません")
            report["data_basis"]["market_file"] = dict(path=str(market_path.relative_to(home)), sha256=market_sha)
            ledger.write(home / "scorecard.json", report)
            return write_result(dict(scored_through=report["scored_through"], decision_days=report["decision_days"],
                                     comparison=report["portfolio"]["comparison"],
                                     comparison_reasons=report["portfolio"]["comparison_reasons"],
                                     scorecard=str(home / "scorecard.json"),
                                     unconfirmed=report["unconfirmed"], unproven=report["unproven"],
                                     data_basis={k: report["data_basis"][k] for k in ("fetched_at", "calendar_sha256")},
                                     summary=report["summary"],
                                     portfolio={k: dict(equity_yen=v["equity_yen"], positions=v["positions"],
                                                        cash_yen=v["cash_yen"])
                                                for k, v in (report["portfolio"] or {}).get("strategies", {}).items()}))
        except MarketDataError as err:  # the data source failed: retry later, the day's files are not at fault
            forward.exit(ledger.TEMPORARY_FAILURE, f"forward: {err}\n")
        except (OSError, ValueError, TypeError, KeyError, IndexError, InvalidOperation) as err:
            forward.exit(1, f"forward: {err}\n")
    if args.command == "backtest-diagnostics":
        from .diagnostics import freeze, score

        try:
            if args.comparison_step == "freeze":
                report = freeze(read_json(args.inputs_file), read_json(args.ai_decisions_file),
                                read_json(args.config_file))
            else:
                report = score(read_json(args.frozen_file), read_json(args.results_file))
            return write_result(report)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
            comparison.exit(1, f"backtest-diagnostics: {err}\n")
    if args.command in ("quantify", "backtest-inputs", "backtest"):
        from decimal import InvalidOperation
        from .backtest import replay
        from .history import (attach_qualitative, disclosure_dataset, market_dataset, overseas_dataset,
                              supply_dataset)
        from .quantitative import dated_inputs
        if not api_key:
            parser.error("JQUANTS_API_KEY must be set")
        try:
            config = read_json(args.config_file)
            source = JQuantsMarketData(api_key, retry_rate_limits=True)
            if args.command == "quantify":
                if JAPAN.available_from(args.date) > datetime.now(JAPAN.timezone):
                    raise ValueError("日足の配信目安17時以降に実行してください")
                day = args.date.isoformat()
                config["validation_windows"] = [[day, day]]
                sessions, series = market_dataset(source, config, args.date)
                inputs = dated_inputs(sessions, series, config, disclosure_dataset(source, config),
                                      supply_dataset(source, config, args.date),
                                      overseas_dataset(config, args.date))
                attach_qualitative(inputs, config)
                return write_result(inputs)
            if args.command == "backtest-inputs":
                end = date.fromisoformat(config["validation_windows"][-1][1])
                if end >= datetime.now(JAPAN.timezone).date():
                    raise ValueError("入力生成には終了済みの日付を指定してください")
                sessions, series = market_dataset(source, config, end)
                inputs = dated_inputs(sessions, series, config, disclosure_dataset(source, config),
                                      supply_dataset(source, config, end), overseas_dataset(config, end))
                attach_qualitative(inputs, config)
                return write_result(inputs)
            end = date.fromisoformat(config["followup_end"])
            if end >= datetime.now(JAPAN.timezone).date():
                raise ValueError("採点には終了済みの日付を指定してください")
            inputs = read_json(args.inputs)
            overlays = read_json(args.ai_decisions) if args.ai_decisions else None
            sessions, series = market_dataset(source, config, end)
            return write_result(replay(sessions, series, config, inputs, overlays,
                                       disclosure_dataset(source, config), supply_dataset(source, config, end),
                                       overseas_dataset(config, end)))
        except (ValueError, TypeError, KeyError, IndexError, InvalidOperation, MarketDataError, OSError) as err:
            message = f"{args.command}: {err}\n"
            {"backtest-inputs": prepare, "backtest": replay_parser, "quantify": quantify
             }[args.command].exit(1, message)
    if args.command == "portfolio":
        from decimal import InvalidOperation
        from .portfolio import compare_allocations
        try:
            plan = read_json(args.plan_file)
            if (args.quant_inputs is None) != (args.horizon is None):
                raise ValueError("--quant-inputs と --horizon は一緒に指定してください")
            if args.hypothetical == bool(args.quant_inputs):
                raise ValueError("売買案には --quant-inputs を、手入力の比較には --hypothetical を指定してください")
            daily = None
            if args.quant_inputs:
                cutoff = datetime.fromisoformat(plan["as_of"])
                daily = read_json(args.quant_inputs)[cutoff.astimezone(JAPAN.timezone).date().isoformat()]
            report = compare_allocations(plan, daily, args.horizon)
            if args.hypothetical:
                report["hypothetical_preference"] = report["proposal_for_user_review"]
                report["proposal_for_user_review"] = None
            return write_result(report)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, InvalidOperation) as err:
            portfolio_parser.exit(1, f"portfolio: {err}\n")
    if args.command == "decision":
        from .decision import evaluate, validate_decision
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key and not args.assessment:
            decision_parser.error("OPENAI_API_KEY must be set or --assessment supplied")
        try:
            evidence_data = read_json(args.evidence_file)
            case = read_json(args.case)
            if args.assessment:
                report = validate_decision(evidence_data, case, read_json(args.assessment))
                model = "externally_supplied"
            else:
                model = os.environ.get("STOCKPILOT_OPENAI_MODEL", "").strip() or DEFAULT_MODEL
                report = evaluate(evidence_data, case, OpenAIStockAnalyzer(key, model))
        except (OSError, ValueError, TypeError, AttributeError, KeyError, ModelError) as err:
            decision_parser.exit(1, f"decision: {err}\n")
        return write_result({**report, "model": model})
    if args.command == "review":
        from .review import review, validate_review
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key and not args.assessment:
            review_parser.error("OPENAI_API_KEY must be set")
        model = os.environ.get("STOCKPILOT_OPENAI_MODEL", "").strip() or DEFAULT_MODEL
        try:
            with open(args.evidence_file, encoding="utf-8") as stream:
                evidence_data = json.load(stream)
            if args.assessment:
                with open(args.assessment, encoding="utf-8") as stream:
                    report = validate_review(evidence_data, json.load(stream))
                model = "externally_supplied"
            else:
                report = review(evidence_data, OpenAIStockAnalyzer(key, model))
        except (OSError, ValueError, TypeError, KeyError, ModelError) as err:
            review_parser.exit(1, f"review: {err}\n")
        return write_result({**report, "model": model})
    if args.command in ("evidence", "events"):
        from .evidence import collect, download
        if args.as_of.utcoffset() is None or args.as_of > datetime.now(JAPAN.timezone):
            parser.error("--as-of requires a timezone and must not be in the future")
        if args.command == "events":
            from .company_news import tdnet
            cutoff = args.as_of.astimezone(JAPAN.timezone)
            rows, missing = tdnet(cutoff, download)
            candidates = {}
            for row in rows:
                if row["topics"]:
                    candidates.setdefault(row["code"], []).append(row)
            write_result(dict(as_of=cutoff, status="partial" if missing else "ok",
                              source="TDnet", candidates=candidates, missing=missing))
            return int(bool(missing))
        source = JQuantsMarketData(api_key, retry_rate_limits=True) if api_key else None
        try:
            materials = read_json(args.materials) if args.materials else None
            previous = read_json(args.previous) if args.previous else None
            if previous is not None and materials is None:
                raise ValueError("--previous requires --materials")
            report = collect(source, args.code, args.as_of, fred_key=os.getenv("FRED_API_KEY"),
                             policy_query=args.policy_query, materials=materials, previous=previous,
                             benchmarks=[c for c in dict.fromkeys(args.benchmark) if c != args.code])
        except (OSError, KeyError, TypeError, ValueError) as err:
            evidence.exit(1, f"evidence: {err}\n")
        write_result(report)
        return int(report["status"] == "partial")
    if not api_key:
        parser.error("JQUANTS_API_KEY must be set")
    source = JQuantsMarketData(api_key, retry_rate_limits=args.command == "research")
    now = datetime.now(JAPAN.timezone)
    trade_date = args.date or now.date()

    if args.command == "analyze":
        openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not openai_key:
            analyze.error("OPENAI_API_KEY must be set")
        model = os.environ.get("STOCKPILOT_OPENAI_MODEL", "").strip() or DEFAULT_MODEL
        result = analyze_stock(
            source, OpenAIStockAnalyzer(openai_key, model), args.code, trade_date, now, args.question,
            market=JAPAN,
        )
        return write_result(asdict(result))

    try:
        if args.command == "research":
            report = research_candidates(source, trade_date, now, set(args.code))
            write_result(report)
            return int(report["status"] == "partial")
        result = run_scan(source, trade_date, now, set(args.watch), market=JAPAN)
    except MarketDataError as error:
        json.dump(
            {"trade_date": str(trade_date), "status": "data_error", "reason": str(error)},
            sys.stdout, ensure_ascii=False,
        )
        print()
        return 1

    payload = asdict(result)
    # The domestic scan CLI has historically exposed this amount as turnover_yen.
    for decision in (*payload["new_candidates"], *payload["existing_watchlist"]):
        metrics = decision["metrics"]
        if metrics is not None:
            metrics["turnover_yen"] = metrics.pop("turnover")
    return write_result(payload)


def read_json(path):
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def write_result(result: dict) -> int:
    json.dump(result, sys.stdout, default=str, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
