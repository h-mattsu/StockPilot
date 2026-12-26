"""The watchlist as a page to read away from the desk: which stocks may be bought, in order, and at what limit.

Built after the evening holdings check (``data/holdings/reports/<day>.json``, its ``watchlist`` section) from the
daily bars cache (``data/swing``), and written as Markdown to ``data/watch/<day>.md``. The daily run copies it into
the user's Docs artifact (``publish``).

The order and the prices are arithmetic, not a validated method:

- Orders for the day (``order_plan``, 2026-12-20, outside review): the candidates are not all ordered. The page opens with
  the stocks held (``held_today``) and then the orders that keep every limit even when all of them fill.
- Order: first the stocks whose own buy conditions were met on the close (not held, no results expected while held,
  no reason to stop watching), in the order ``watch_fill.choose`` ranked them (the calmest first; the user's own stocks
  after them, by code); then those still waiting, the one closest to its condition first; then the rest.
- Limit prices: the deepest step of ``LADDER`` (0.5% to 5% under the close) that the next day's low went below on at
  least ``FILL_MIN`` (30%; 45% until 2026-12-19, the user's choice) of the last 60 sessions, never above the user's own
  "at or below" price. A stock whose limit filled on fewer than ``CANDIDATE_MIN`` (25%) of the days (or whose rate is
  unknown) is shown as hard to fill and left out of the candidates. A lower limit buys cheaper and more often does not
  fill; the mean result did not improve with the depth in the past tests.
- Selling (2026-12-20, the user's choice, not validated): a limit (the price reached three times in ten on the day of the
  purchase; the saved plan keeps +1%), -3% stop order, else the third session's close, the purchase day being the first.
- Morning disclosures (2026-12-19, the user's rule): a stock ``morning_news`` holds back is not a candidate.
- Raised limit (2026-12-18, the user's choice, not tested): one step shallower than the suggested limit on
  ``LADDER``, or the close itself above -0.5%, with its fill share; never above the close or the user's own
  price, and none when the suggested limit is already that price. For mornings when the user would rather fill than
  wait; it buys higher when it fills.
- Lowered limit (2026-12-19, the user's choice, not tested): the next step below the suggested limit on
  ``LADDER``, with its fill share, for days when the user would rather buy cheaper and often not fill.
- Exit rates (2026-12-19, the user's choice): of the last 60 sessions with a full holding period after them, those in
  which the suggested depth would have filled, and how many then met the target, the stop or neither (``exit_rates``).
- Sell limits (2026-12-20, the user's choice): prices a fill reaches later the same day, before the -3% stop, five, three
  and one time in ten: multiples of the stock's daily range (``REACH_MULTIPLES``). Prices made this way from 2025 kept
  their shares in 2026 (mini-swing-v10); they tell how often, not that the mean improves (about 0 for each). A stock whose
  conditions are met has a row per buy limit (raised, suggested, lowered), each sold from its own price, and one
  recommended pair: the suggested limit and the price reached three times in ten (``reach_sells``). Their names keep the
  same-day share; the headings add the share by the third session (``REACH_DAY3``, seen data).
- Simulation by limit (2026-12-19, the user's choice): for each candidate, what followed a purchase at the raised, the
  suggested and the lowered limit over the last 60 sessions, with sell limits of ``SIM_TARGETS`` (``simulate``). Listed
  by how seldom the price then fell 2%: over 2017-2026 (seen data) that share carried over to the next purchases, the
  share reaching +1% hardly did. It changes neither the order of the candidates nor the plan.
- Selling guide: ``SELL_GUIDE``, fixed text for the three-session plan. Its figures are exploratory (seen data).
- Ordered in advance (2026-12-19, the user's choice, not validated): a stock that only waits to close under its 20-day
  average and is within ``NEAR_MAX`` (1.5%) of it joins the candidates, after those whose conditions were met, the
  nearest first (``is_near``). Its limit is never above the average, so a fill is under it. Over 2017-2026 (seen data)
  such limits filled on 37-38% of the days and averaged -0.05/+0.09%, like the ordinary candidates (about 0).
- Deep limits (2026-12-19, the user's choice, not validated): a stock moving ``RANGE_MAX`` (3%) or more a day gets no
  ordinary limit but one ``DEEP_DEPTH`` (7%) under the close, to be sold at the close of the day it fills; recommended
  only once its buy conditions are met and it closed below its 20-day average, the others are listed as passed over.
  Over 2017-2026 (seen data, stocks whose forecast was at least last year's profit and not cut) such limits filled on
  4-10% of the days and sold at that close averaged +0.34..+0.52%. ``DEEP_AFTER`` is how often the price then came back
  or fell further. Held three days they averaged more only through market-wide falls: about 0 on the other days.
"""

from datetime import date, datetime, timedelta
from math import floor
from pathlib import Path
import json

from . import daily_picks, held_today, morning_news, order_plan

CRASH_DEPTHS = (0.04, 0.05)  # the limits after an S&P 500 night of -3% or worse (us_overnight.deep_limits, seen data)
CRASH_FILLS = 3  # at most this many purchases, so this many orders at once, on such a day (the user, 2026-12-20; not measured)
DEPTHS = (0.005, 0.01, 0.02, 0.03)
LOOKBACK = 60
LADDER = (0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05)  # the steps of the suggested, raised and lowered limits
FILL_MIN = 0.30  # the deepest limit that filled on at least this share of the last 60 sessions
CANDIDATE_MIN = 0.25  # under this share (or unknown) a stock is not a candidate for the free slots
RANGE_DAYS = 20
RANGE_MIN = 0.005  # a stock moving less than this a day (high - low) hardly trades: not a candidate (the user, 2026-12-19)
RANGE_MAX = 0.03  # from this daily range on: only the deep limit, sold the same day
NEAR_MAX = 0.015  # a stock at most this far above the 20-day average it waits to fall under is ordered in advance
NO_CAP = "no_cap"  # slots_free shown on the page when the user keeps no limit on the names held
DEEP_MAX = 2  # deep limits resting at once, within the same slots and cash as the ordinary orders
DEEP_DEPTH = 0.07
# After a deep fill: the change from the purchase, the share there at that day's close (for the fall: touched that day),
# the share that touched it within three sessions. The worse of 2017-2021 and 2022-2026 (exploratory, seen data).
DEEP_AFTER = ((0.01, 38, 80), (0.03, 20, 66), (0.05, 9, 54), (-0.05, 16, 48))
# TSE daily price limits by the previous close (below the first number: that many yen up or down).
PRICE_LIMITS = ((100, 30), (200, 50), (500, 80), (700, 100), (1000, 150), (1500, 300), (2000, 400), (3000, 500),
                (5000, 700), (7000, 1000), (10000, 1500), (15000, 3000), (20000, 4000), (30000, 5000), (50000, 7000))
TICKS = ((3000, 1), (5000, 5), (30000, 10), (50000, 50), (300000, 100))  # TSE standard; finer ones also accept these
NOTE = ("監視リストの自動の銘柄は、予想ROEと会社の利益予想の修正を合わせた順位の上半分で、過去60日に3日以内で−5%まで下げた日が少ない半分のものです。"
        "並び順は、下がりにくい順（ご自分で入れた銘柄はその後）。"
        "2017〜2026年の既に見たデータでは、この選び方で20日平均より下の銘柄を買うと、−3%以上の負けは100回に1〜2回（選ばない場合は3〜5回）でしたが、"
        "当日の引けで売った平均はほぼ0でした。3営業日目まで待つと、−3%以上の負けは100回に12回ほどに増えます。利益が出る証明ではありません（正式な検証は未実施）。"
        "業績の良さや下がりにくさで平均の利益が増えることは、1〜3日の売買の検証（mini-swing-v8）で確認できていません。"
        "指値は計算で出した目安で、過去の検証（mini-swing-v6）では、いつも −1% で置く場合と差を確認できませんでした。安い指値ほど約定しない日が増えます（買わない日があってよい）。"
        "「20日平均からの離れ方が小さい順」は、このページとは別に前向きに比べています（mini-swing-f1、判定は2027年12月）")


SELL_GUIDE = (
    "## 買えた後の売り方（3営業日目の引けまで）", "",
    "1. **買えたらすぐ** 利益確定の指値（表の「5割で届く売値」）と損切りの逆指値（買えた値段の−3%）を置く。"
    "監視リストで別の値に決めた銘柄は、その値を使う。",
    "2. **利益確定の値段に届いた** そこで売り終わり。",
    "3. **その日に届かない** 売らずに持ち越し、次の日も同じ値段で待つ。**当日限りの注文は引けで消えるので、次の寄付き前に両方を置き直す**。"
    "損切りの値段は下げない。",
    "4. **3営業日目になっても届かない** 買った日を1日目と数え、3日目の15:20ごろまでに残った売り注文を取り消し、"
    "**マイナスでもその日の引けで売る**（引成）。",
    "5. **持ち越す前と毎朝** 開示を確かめる。決算発表の予定が3日目までにある銘柄は持ち越さず、その日の引けで売る。"
    "下方修正など悪い開示や、読んでも良し悪しを判断できない開示が出たら、期限を待たずに売る。",
    "6. **買えていない注文** その日で終わり。翌日は新しいページの指値で置き直す。持ち越した銘柄も保有の枠に数える。",
    "7. **約定に気づけない日** 買い注文を置かない。損切りの注文を置けないまま持つことになるためです。", "",
    "「その日の引けで売る」と書いてある表（深い指値など）の指値で買った銘柄は、持ち越さずに買った日の引けで売ります。"
    "すでに持っている銘柄は、買ったときに決めた売り方のままです。", "",
    "過去約2年（2024年12月〜2026年11月、「目安」の指値で買えた1,573回、1分足と日足）の結果です。", "",
    "| 売り方 | 勝率 | 約−3%以下の負け | 1回平均 | 最悪 |", "| --- | --- | --- | --- | --- |",
    "| 3割で届く売値・当日の引けで売る | 53% | 2% | −0.03% | −3.1% |",
    "| 3割で届く売値・3営業日目の引けまで待つ | 69% | 12% | +0.04% | −7.4% |",
    "| +0.5%で利確・当日の引けで売る（参考） | 60% | 2% | −0.05% | −3.1% |", "",
    "標準の「5割で届く売値」は、見出しのとおり3日目までに約77%が届きます。この売値で3日待った場合の勝率と平均は測っていません。"
    "待つと勝つ回数は増えますが、大きめの負けも増えます。平均が良かったのは2025年までで、2026年は−0.05%でした。利益が出る売り方とは確認できていません。"
    "**−3%の逆指値は、翌朝に大きく下げて始まると−3%より下で売れます**。既に見たデータの集計で、検証ではありません（手数料0円。3行目は一律+0.5%で数えた mini-swing-v9 の値）。", "")


def tick_floor(price):
    step = next((s for limit, s in TICKS if price <= limit), 500)
    return floor(price / step) * step


def yen(v):
    return f"{v:,.0f}" if v == int(v) else f"{v:,.1f}"


def recent_bars(cache, codes, day, sessions=LOOKBACK + 25):
    """``{code: [(date, open, high, low, close, raw close), ...]}`` up to ``day`` (prices in today's yen)."""
    from .swing_data import load

    _, bars, _, _ = load(cache, day - timedelta(days=sessions * 2), day)
    out = {c: [] for c in codes}
    for d, rows in bars():
        for c in codes:
            b = rows.get(c)
            if b and None not in b[:4]:
                out[c].append((d, b[0], b[1], b[2], b[3], b[6]))
    return {c: v[-sessions:] for c, v in out.items()}


def fill_rates(bars, depths=DEPTHS, lookback=LOOKBACK):
    """Share of the last ``lookback`` days whose next low went strictly below the limit that day's close gives at each
    depth (rounded down to the tick, as the order would be). A low equal to the limit is not counted: the order may
    stand in the queue and not fill."""
    pairs = list(zip(bars[:-1], bars[1:]))[-lookback:]
    if not pairs:
        return {}
    return {d: sum(nxt[3] < tick_floor(now[4] * (1 - d)) for now, nxt in pairs) / len(pairs) for d in depths}


def exit_rates(bars, depth, plan, lookback=LOOKBACK, multiple=None):
    """What happened after a limit ``depth`` below the close filled: ``dict(fills, target, target_max, stop, stop_min)`` in
    days, or None without a fill. The rest were sold at the close of the last session.

    With ``multiple`` the sell limit is the page's: that many daily ranges, as known at the close before the purchase,
    above the purchase (``reach_price``); otherwise the plan's target. ``stop_min`` leaves out the stops before which the
    target may already have sold, on the fill day or on the day of the stop: daily bars do not tell which came first.

    Bought at the limit, or at the open when that is lower. On daily bars the order within a day is unknown: a day that
    reaches both counts as the stop, and on the fill day the target counts only when the close is above it (the high may
    have come before the fill); ``target_max`` counts it whenever the high is. Touching the target is not a fill; touching the stop triggers it. Days without a full
    holding period after them are left out, so that a quick target or stop is not counted more than a slow exit."""
    hold = plan["max_sessions"]
    fills = target_hits = most = stop_hits = stop_sure = 0
    for i in range(max(0, len(bars) - hold - lookback), len(bars) - hold):
        limit, days = tick_floor(bars[i][4] * (1 - depth)), bars[i + 1:i + 1 + hold]
        if days[0][3] >= limit:
            continue
        target, stop = plan_prices(min(limit, days[0][1]), plan)
        if multiple is not None:
            moves = daily_range(bars[:i + 1])
            if not moves:
                continue
            target = reach_price(min(limit, days[0][1]), moves, multiple)
        fills += 1
        for n, b in enumerate(days):
            if b[3] <= stop:
                stop_hits += 1
                break
            if target is not None and (b[4] if n == 0 else b[2]) > target:
                target_hits += 1
                break
        for b in days:
            if b[3] <= stop:
                break
            if target is not None and b[2] > target:
                most += 1
                break
        for b in days:
            if target is not None and b[2] > target:
                break
            if b[3] <= stop:
                stop_sure += 1
                break
    return dict(fills=fills, target=target_hits, target_max=most, stop=stop_hits, stop_min=stop_sure) if fills else None


SIM_TARGETS = (0.5, 1.0, 1.5, 2.0)
SIM_BASE = 1.0  # the target whose mean result is shown
SIM_DROP = 0.02


def simulate(bars, depth, plan, lookback=LOOKBACK):
    """Purchases at a limit ``depth`` below the close over the last ``lookback`` sessions, replayed under the plan's
    stop and deadline with each sell limit of ``SIM_TARGETS``; None without a fill.

    ``drop`` counts the purchases after which a low came ``SIM_DROP`` under the purchase price. Each target has two
    counts and two mean results (yen a share): on the fill day the high may have come before the purchase, so the first
    counts the target only when the close is above it (as ``exit_rates``) and the second whenever the high is. Otherwise
    as ``exit_rates``; a later open beyond the stop or the target trades at that open."""
    hold = plan["max_sessions"]
    start = max(0, len(bars) - hold - lookback)
    bought = []
    for i in range(start, len(bars) - hold):
        limit, days = tick_floor(bars[i][4] * (1 - depth)), bars[i + 1:i + 1 + hold]
        if days[0][3] < limit:
            bought.append((min(limit, days[0][1]), days))
    if not bought:
        return None

    def result(buy, days, pct, high_counts):
        target, stop = tick_floor(buy * (1 + pct / 100)), tick_floor(buy * (1 + plan["stop_pct"] / 100))
        for n, b in enumerate(days):
            if b[3] <= stop:
                return False, (min(b[1], stop) if n else stop) - buy
            if (b[2] if n or high_counts else b[4]) > target:
                return True, (max(b[1], target) if n else target) - buy
        return False, days[-1][4] - buy

    targets = {}
    for pct in SIM_TARGETS:
        runs = [[result(buy, days, pct, high_counts) for buy, days in bought] for high_counts in (False, True)]
        targets[pct] = dict(hits=[sum(hit for hit, _ in r) for r in runs],
                            mean=[sum(gain for _, gain in r) / len(r) for r in runs])
    return dict(fills=len(bought), days=len(bars) - hold - start, targets=targets,
                drop=sum(min(b[3] for b in days) <= buy * (1 - SIM_DROP) for buy, days in bought))


TIGHT_STOP = -2.0  # shown beside the plan's stop for comparison (the user, 2026-12-19); the plan keeps its own

# How many daily ranges above the purchase five, three and one in ten fills rose later the same day before the -3% stop,
# by the kind of buy limit, on minute bars (mini-swing-v10, 2024-12-20 to 2026-11-30).
REACH_MULTIPLES = {"上げる": {50: 0.335, 30: 0.553, 10: 0.953}, "目安": {50: 0.327, 30: 0.529, 10: 0.957},
                   "下げる": {50: 0.344, 30: 0.587, 10: 1.137}}
# The sections "保有株：先にすること" and "今日の注文案" are left off the page (the user, 2026-12-21); the summary at the
# head still gives the holdings' deadlines and how many new orders fit.
ORDER_SECTIONS = False
# The list shows every stock whose conditions are met, with its limits, whether or not it is held or a slot is free
# (the user, 2026-12-22: "保有銘柄の件は忘れてもいい。純粋にリストを出して"). How many new orders fit is still the
# summary's at the head of the page.
LIST_IGNORES_HOLDINGS = True
SIM_SECTION = False  # "指値ごとのシミュレーション" is left off too: the page is long (the user, 2026-12-21)
BEST_SHARE = 50  # the standard take-profit: reached on half of the fills (the user, 2026-12-21; 30 from 2026-12-20)
MEASURED_PLAN = {k: daily_picks.DEFAULT_PLAN[k] for k in ("target_pct", "stop_pct", "max_sessions")}
# In % of the fills at the suggested limit, held to the day's close and to the third session's: the same sell prices
# reached before the -3% stop, and the stops touched (docs/analysis/mini-swing/reach-days.json, seen data).
REACH_DAY1, REACH_DAY3 = {50: 50, 30: 32, 10: 11}, {50: 77, 30: 66, 10: 44}
TOUCHED = {-2.0: (6, 28), -3.0: (2, 14)}


def reach_price(buy, moves, multiple):
    """The sell limit ``multiple`` times the stock's daily range (``daily_range``) over ``buy``, at least a tick above."""
    price = tick_floor(round(buy * (1 + multiple * moves), 6))
    return price if price > buy else tick_floor(buy) + next((t for top, t in TICKS if buy < top), 1000)


def reach_sells(name, price, plan, moves):
    """``{share: price}`` of the sell limits for a purchase at ``price``; empty for another plan than the measured one."""
    if not moves or any(plan.get(k) != v for k, v in MEASURED_PLAN.items()):
        return {}
    return {s: reach_price(price, moves, k) for s, k in REACH_MULTIPLES[name].items()}


def daily_range(bars):
    """Average (high - low) / close of the last ``RANGE_DAYS`` bars; None with fewer bars."""
    last = bars[-RANGE_DAYS:]
    return sum((b[2] - b[3]) / b[4] for b in last) / len(last) if len(last) == RANGE_DAYS else None


def deep_limit(close, ceiling=None):
    """The limit ``DEEP_DEPTH`` under the close, never above the user's own price; None at or below the day's price
    limit (the order would be refused)."""
    width = next((w for top, w in PRICE_LIMITS if close < top), None)
    price = tick_floor(round(close * (1 - DEEP_DEPTH), 6))  # 1,000 yen: 930, not 929.99
    if ceiling is not None:
        price = min(price, tick_floor(ceiling))
    if width is None or not close - width < price < close:
        return None
    return dict(price=price, depth_pct=100 * (1 - price / close))


def condition_gap(row, buy):
    """How far the close is from the unmet price conditions, in % of the close; None when only dates are unmet."""
    close, gaps = row["close"], []
    for c in row["conditions"]:
        if c["met"]:
            continue
        if c["key"] in ("at_or_below", "at_or_above"):
            gaps.append(100 * abs(close - float(buy[c["key"]])) / close)
        elif c["key"] in ("above_sma", "below_sma") and c.get("level") is not None:
            gaps.append(100 * abs(c["level"] - close) / close)
    return max(gaps) if gaps else None


def own_ceiling(entry, row=None):
    """The highest price the user's own conditions allow: "at or below", or the average of "below its average"."""
    found = [entry.get("buy", {}).get("at_or_below")]
    found += [c.get("level") for c in (row or {}).get("conditions", []) if c["key"] == "below_sma"]
    found = [v for v in found if v is not None]
    return min(found) if found else None


def raised_limit(close, pick, history, ceiling=None):
    """One step shallower than ``pick`` (the next step of ``LADDER`` or the close whose price is higher), at most the
    close and the user's own price; None when there is no higher price within those."""
    for d in sorted((0.0,) + LADDER, reverse=True):
        price = tick_floor(close * (1 - d))
        if price <= pick["price"]:
            continue
        if ceiling is not None and price > ceiling:
            return None
        rate = fill_rates(history, (d,)).get(d)
        return dict(depth_pct=100 * (1 - price / close), price=price, fill_pct=None if rate is None else round(100 * rate))
    return None


def lowered_limit(close, pick, history):
    """The first step of ``LADDER`` whose price is below ``pick``, with its fill share; None below the last."""
    for d in LADDER:
        price = tick_floor(close * (1 - d))
        if price < pick["price"]:
            rate = fill_rates(history, (d,)).get(d)
            return dict(depth_pct=100 * (1 - price / close), price=price,
                        fill_pct=None if rate is None else round(100 * rate))
    return None


def plan_prices(price, plan):
    target = tick_floor(price * (1 + plan["target_pct"] / 100)) if plan.get("target_pct") is not None else None
    stop = tick_floor(price * (1 + plan["stop_pct"] / 100))
    return target, stop


def build(report, watch_entries, bars, screen_rank=None, waiting=None):
    """Rows in page order with their prices; ``watch_entries`` are the watchlist file's entries (for buy limits),
    ``waiting(code)`` why this morning's disclosures hold a stock back (``morning_news.reason_to_wait``).
    Results that the evening check already read after the close hold it back in the evening's page too."""
    by_code = {e["code"]: e for e in watch_entries}
    rows = []
    for r in report["watchlist"]["entries"]:
        entry = by_code.get(r["code"], {})
        history = bars.get(r["code"], [])
        closes = [b[4] for b in history]
        sma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
        low20 = min(b[3] for b in history[-20:]) if len(history) >= 20 else None
        rates = fill_rates(history)
        days = min(len(history) - 1, LOOKBACK) if history else 0
        close = r.get("close")
        row = dict(code=r["code"], name=r["name"], status=r["status"], close=close, sma20=sma20, low20=low20,
                   conditions=r["conditions"], cancel=r["cancel"], breaks=r.get("breaks", []),
                   next_earnings=r.get("next_earnings"), earnings_in_plan=r.get("earnings_in_plan"),
                   earnings_through=r.get("earnings_through"),
                   earnings_announced=r.get("earnings_announced"),
                   disclosures=r.get("disclosures", []), plan=r["plan"], size=r.get("size"), note=entry.get("note"),
                   cancel_terms=entry.get("cancel", {}), fill_days=days, max_loss_yen=entry.get("max_loss_yen"),
                   waiting=morning_news.results_reason(r.get("disclosures"), report.get("date"))
                   or (waiting(r["code"]) if waiting else None))
        if close is None:
            row["group"] = 3
            rows.append(row)
            continue
        ceiling = own_ceiling(entry, r)
        long_hold = r["plan"].get("through_earnings") is True
        levels = []
        for d in DEPTHS:
            price = tick_floor(close * (1 - d))
            levels.append(dict(depth_pct=100 * d, price=price, fill_pct=round(100 * rates[d]) if d in rates else None))
        steps = fill_rates(history, LADDER)
        depth = max((d for d in LADDER if steps.get(d, 0) >= FILL_MIN), default=LADDER[0])
        pick = dict(price=tick_floor(close * (1 - depth)), fill_pct=round(100 * steps[depth]) if steps else None)
        if long_hold:
            # Held for months: one order at the user's own price (or the close when that is lower), not the
            # mini-swing ladder under the close.
            price = tick_floor(min(close, ceiling) if ceiling is not None else close)
            own = fill_rates(history, (1 - price / close,)).get(1 - price / close)
            pick = dict(price=price, own=ceiling is not None and price < close,
                        fill_pct=None if own is None else round(100 * own))
        elif ceiling is not None and pick["price"] > ceiling:
            depth = 1 - ceiling / close
            own = fill_rates(history, (depth,)).get(depth)
            pick = dict(depth_pct=100 * depth, price=tick_floor(ceiling), own=True,
                        fill_pct=None if own is None else round(100 * own))
        pick["depth_pct"] = 100 * (1 - pick["price"] / close)  # from the close to the price actually shown
        row["raised"] = None if long_hold else raised_limit(close, pick, history, ceiling)
        row["lowered"] = None if long_hold else lowered_limit(close, pick, history)
        row["sims"] = [(name, limit, simulate(history, limit["depth_pct"] / 100, r["plan"]))
                       for name, limit in (("上げる", row["raised"]), ("目安", pick), ("下げる", row["lowered"])) if limit]
        # The stops are counted with the sell limit shown beside them (a past count with another target is another trade).
        ranged = all(r["plan"].get(k) == v for k, v in MEASURED_PLAN.items())
        of = {name: REACH_MULTIPLES[name][BEST_SHARE] if ranged else None for name in REACH_MULTIPLES}
        row["options"] = [dict(name=name, **{k: limit.get(k) for k in ("price", "depth_pct", "fill_pct")},
                               sells=reach_sells(name, limit["price"], r["plan"], daily_range(history)),
                               target=plan_prices(limit["price"], r["plan"])[0],
                               # Held for months: the few overlapping windows of 85 sessions are not past cases.
                               exits=False if long_hold else exit_rates(history, limit["depth_pct"] / 100, r["plan"], multiple=of[name]),
                               stop=plan_prices(limit["price"], r["plan"])[1],
                               tight=dict(price=plan_prices(limit["price"], dict(r["plan"], stop_pct=TIGHT_STOP))[1],
                                          exits=False if long_hold else exit_rates(history, limit["depth_pct"] / 100,
                                                           dict(r["plan"], stop_pct=TIGHT_STOP), multiple=of[name])))
                          for name, limit in (("上げる", row["raised"]), ("目安", pick), ("下げる", row["lowered"])) if limit]
        # The mini-swing screens (hard to fill, hardly moving, wide mover) do not apply to a plan held for months.
        row["long_hold"] = long_hold
        row["hard_fill"] = not long_hold and (pick.get("fill_pct") is None or pick["fill_pct"] < 100 * CANDIDATE_MIN)
        moves = daily_range(history)
        row["still"] = not long_hold and moves is not None and moves < RANGE_MIN
        row["wide"] = not long_hold and moves is not None and moves >= RANGE_MAX
        row["range_pct"] = None if moves is None else 100 * moves
        row["deep"] = deep_limit(close, ceiling) if row["wide"] else None
        if row["deep"]:
            depth = row["deep"]["depth_pct"] / 100
            row["deep"]["fill"] = fill_rates(history, (depth,)).get(depth)
        max_yen = report["watchlist"].get("rules", {}).get("max_yen")
        row["lot_yen"] = round(pick["price"] * 100)
        row["max_yen"] = max_yen
        row["deep_over_yen"] = bool(max_yen) and bool(row["deep"]) and row["deep"]["price"] * 100 > max_yen
        row.update(levels=levels, pick=pick, plan_prices=plan_prices(pick["price"], r["plan"]),
                   below_sma_pct=None if sma20 is None else 100 * (close / sma20 - 1), gap_pct=condition_gap(r, entry.get("buy", {})))
        if r["status"] == "buy" and not r.get("earnings_in_plan") and not r["cancel"]:
            row["group"] = 0
        elif r["status"] == "wait" and not r.get("earnings_in_plan") and not r["cancel"]:
            row["group"] = 1
        else:
            row["group"] = 2
        rows.append(row)
    rank = screen_rank or {}
    for row in rows:
        row["screen_place"] = rank.get(row["code"])
    key = {0: lambda x: (x["hard_fill"] or x["still"] or x["wide"], x["screen_place"] if x["screen_place"] is not None else 10 ** 6),
           1: lambda x: x.get("gap_pct") if x.get("gap_pct") is not None else 99,
           2: lambda x: 0, 3: lambda x: 0}
    return sorted(rows, key=lambda x: (x["group"], key[x["group"]](x), x["code"]))


GROUPS = {0: "終値条件を満たした（自分で決めた買う条件を、その日の終値で満たした）",
          1: "まだ待つ（条件まであと少しの順）",
          2: "今は買わない（保有中・保有期間中に決算・やめる条件に当たった）",
          3: "今日の値段がない"}
STATUS = dict(held="保有中", cancel="やめる条件に当たった", buy="条件を満たした", wait="条件待ち",
              buy_no_slot="条件を満たしたが枠がない", data_short="データ不足", price_missing="値段なし")


def type_text(row):
    """The stock's type (``stock_types``), bold when it is a down type, or ""."""
    from .stock_types import AVOID, mark

    text = mark(row.get("types") or [])
    return f"**{text}**" if set(row.get("types") or []) & set(AVOID) else text


def label(row):
    code = row["code"][:4]
    return row["name"] if f"（{code}）" in row["name"] else f"{row['name']}（{code}）"


def stamp(made, preopen=None, target=None):
    """The edition indicates which check ran. Quote availability belongs in the market table."""
    edition = "夕方版" if preopen is None else "朝版"
    return f"**{edition}** ／ 更新 {made:%Y-%m-%d %H:%M} JST" + (f" ／ **{short_day(target)}の注文用**" if target else "")


WEEKDAYS = "月火水木金土日"


def short_day(d):
    return f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）"


def new_deadline(orders, next_sessions):
    """Group only the selected orders by their actual holding period, including same-day exits."""
    groups = {}
    for order in orders:
        groups.setdefault(order["sessions"], []).append(order["name"])
    deadlines = []
    for hold, names in sorted(groups.items()):
        if not next_sessions or len(next_sessions) < hold:
            when = "未確認"
        else:
            when = f"{short_day(next_sessions[hold - 1])}の引け"
        duration = "買った当日。持ち越さない" if hold == 1 else f"買付日を含む{hold}営業日目"
        if len(groups) == 1:
            return f"{when}（{duration}）" if when != "未確認" else when
        deadlines.append(f"{when}（{duration}） {'・'.join(names)}")
    return " ／ ".join(deadlines)


def lead(day, rows, slots_free=None, next_sessions=None, news=None, crash=None, surge=None):
    """What the page stands on, under the stocks held and the day's orders."""
    met = [r for r in rows if r["group"] == 0]
    buyable = [r for r in rows if is_candidate(r)]
    near = sum(r["group"] == 1 for r in buyable)
    left_out = len(met) - (len(buyable) - near)
    target = short_day(next_sessions[0]) if next_sessions else "未確認"
    slots = "上限なし" if slots_free == NO_CAP else f"{slots_free}銘柄" if slots_free is not None else "未確認"
    out = [f"- **米国急落の朝（S&P 500 {crash:+.2f}%）** 今日の指値は「米国急落の朝の指値」の表を使う。"
           f"同時に出す買い注文は{CRASH_FILLS}銘柄まで（深い指値も含む）"] if crash is not None else []
    if surge is not None:
        out.append(f"- **米国急騰の朝（S&P 500 {surge:+.2f}%）** 寄付きで追いかけて買わない。指値を上げない。"
                   "「米国急騰の朝の注意」を先に読む")
    out += [f"- **朝の開示確認** {news}"] if news else []
    return "\n".join(out + [
        f"- **基準の終値** {day} ／ **注文対象日** {target}。ほかの日のページや報告の候補は、この日の注文に使わない",
        f"- **監視** {len(rows)}銘柄 ／ **終値条件を満たした** {len(met)}銘柄"
        + (f"（うち届きにくい・値動きが小さすぎる・大きすぎる・開示で見送り {left_out}銘柄は候補から外す）" if left_out else "")
        + (f" ／ **条件の手前で先に指値を置ける** {near}銘柄" if near else "")
        + f" ／ **保有の空き枠** {slots}"])


def offers(rows, crash=None):
    """The candidates as orders in their order (``order_plan.make``): the standard limit and its sale, then the deep ones.

    The morning after a US crash the ordinary ones use the shallower of that morning's two limits, sold the same day."""
    out = []
    for r in ordered(rows):
        if not is_candidate(r):
            continue
        x = next(x for x in r["options"] if x["name"] == "目安")
        if crash is None or is_long(r):  # a stock held for months keeps its own limit and selling terms
            hold = r["plan"]["max_sessions"]
            out.append(dict(code=r["code"], name=label(r), limit=x["price"], stop=x["stop"],
                            sessions=hold, max_loss_yen=r.get("max_loss_yen"),
                            target=x["sells"].get(BEST_SHARE) or x.get("target"),
                            until="当日の引け" if hold == 1 else f"{hold}営業日目の引け"))
            continue
        price = crash_price(r, CRASH_DEPTHS[0])
        out.append(dict(code=r["code"], name=label(r), limit=price, stop=plan_prices(price, dict(stop_pct=-3.0))[1],
                        target=None, sessions=1, max_loss_yen=r.get("max_loss_yen"), until="当日の引け"))
    for r in deep_choice(rows)[:DEEP_MAX]:
        price = r["deep"]["price"]
        out.append(dict(code=r["code"], name=label(r), limit=price, stop=plan_prices(price, r["plan"])[1], target=None,
                        sessions=1, max_loss_yen=r.get("max_loss_yen"), until="当日の引け", kind="（深い指値）"))
    return out


def crash_price(row, depth):
    """Never above the user's own price."""
    return min(tick_floor(round(row["close"] * (1 - depth), 6)), row["pick"]["price"])


def crash_section(rows, crash):
    """Only on the morning after an S&P 500 night of -3% or worse: a deep limit 4% and 5% under each candidate's close."""
    if crash is None:
        return []
    out = ["## 米国急落の朝の指値", "",
           f"前夜のS&P 500は{crash:+.2f}%でした。今日は下の「買い候補の銘柄と指値」の値段ではなく、**終値の−4〜−5%の指値**を使います。",
           f"- **同時に出す買い注文は{CRASH_FILLS}銘柄まで**（深い指値も数に入れます）。出す銘柄数は上の「今日のまとめ」で絞っています",
           "- **1銘柄の買い注文は−4%か−5%のどちらか1つ**。届かなければ見送ります",
           "- **買えたら−3%の逆指値を置き、残ればその日の引けで売ります**。寄付きで指値より安く買えたら、買えた値段の−3%に置き直します", ""]
    if any(is_long(r) for r in rows):
        out[-1:-1] = ["- **数か月持つ銘柄（決算をまたぐ前提）はこの表を使いません。** いつもの指値と売り方（損切り・期限）のままです"]
    found = [r for r in ordered(rows) if is_candidate(r) and not is_long(r)]
    if not found:
        return out + ["今日は買い注文を置く候補がありません。", ""]
    out += ["| 銘柄 | 買いの指値<br>（終値から） | 損切り<br>−3% | 100株の金額 |", "| --- | --- | --- | --- |"]
    for r in found:
        for depth in CRASH_DEPTHS:
            price = crash_price(r, depth)
            stop = plan_prices(price, dict(stop_pct=-3.0))[1]
            out.append(f"| **{label(r)}**<br>終値 {yen(r['close'])}円 | **{yen(price)}円**<br>−{100 * (1 - price / r['close']):.1f}% | "
                       f"{yen(stop)}円 | {yen(round(price * 100))}円 |")
    return out + [
        "", "過去（2017〜2026年、S&P 500が−3%以下の翌日34日、売買の多い銘柄全体）では、−4%の指値は約55%、−5%は約42%で買えました。"
        "−3%で損切り、残りは引けで売ると、1回平均は+0.7〜+0.9%でしたが、**4回に1回以上（約27%）は損切り**でした。"
        "日数が少なく、既に見たデータの集計で、検証ではありません。", ""]


def surge_section(surge):
    """Only on the morning after an S&P 500 night of +3% or better: a warning, no prices of its own (every depth lost)."""
    if surge is None:
        return []
    return ["## 米国急騰の朝の注意", "",
            f"前夜のS&P 500は{surge:+.2f}%でした。東京は高く始まりやすい一方、過去はそこから下がる日が多くありました。",
            "- **寄付きで追いかけて買わない**。成行の買いも、高く始まった値段に合わせた指値も置きません",
            "- **買うなら「買い候補の銘柄と指値」の「目安」の指値のまま**。届かなくても上げません",
            "- **今日は新しく買わず、見送ってもかまいません**。指値で安く買えた場合も、過去の平均はマイナスでした", "",
            "| 過去の買い方 | 買えた割合 | 1回平均 | −3%の損切り |", "| --- | --- | --- | --- |",
            "| 寄付きで買う | 100% | −0.80% | 34% |",
            "| 終値の−1%の指値 | 44% | −0.53% | 24% |",
            "| 終値の−3%の指値 | 18% | −0.45% | 25% |",
            "| 終値の−5%の指値 | 7% | −0.42% | 29% |", "",
            "2017〜2026年、S&P 500が+3%以上の翌日21日、売買の多い銘柄全体の集計です（−3%で損切り、残りは引けで売る）。"
            "寄付きは平均+2.0%高く始まり、寄付きから引けまでは平均−0.7%、上がったのは21日のうち3日でした。"
            "日数が少なく、既に見たデータの集計で、検証ではありません。", ""]


def cell(text):
    return str(text).replace("|", "／").replace("\n", " ")


def stopped(exits):
    """How many of the past fills ended at the stop, as counts: they are few, and a bare percentage hides that."""
    if exits is False:
        return "数か月持つので数えない"
    if not exits:
        return "過去の例なし"
    low, high = exits["stop_min"], exits["stop"]
    return f"過去{exits['fills']}回中<br>{high if low == high else f'{low}〜{high}'}回 損切り"


def is_near(row):
    """Waiting only to close under its 20-day average, within ``NEAR_MAX`` of it, on the target and stop plan."""
    unmet = [c for c in row["conditions"] if not c["met"]]
    return (row["group"] == 1 and bool(unmet) and all(c["key"] == "below_sma" and c.get("level") is not None for c in unmet)
            and row.get("gap_pct") is not None and row["gap_pct"] <= 100 * NEAR_MAX
            and row["plan"].get("target_pct") is not None)


def is_candidate(row):
    """Its buy conditions met or nearly so (``is_near``), and neither hard to fill, hardly moving, a wide mover
    nor held back by this morning's disclosures: gets rows in the main table."""
    return (row["group"] == 0 or is_near(row)) and not (row.get("hard_fill") or row.get("still") or row.get("wide")
                                                        or row.get("waiting"))


def verdict(row):
    if row["status"] == "held" and row.get("waiting"):
        return "保有中・開示を確認できず" if row["waiting"] == "開示を確認できず" else "保有中・開示あり：すぐ読む"
    if row["close"] is None:
        return "値段なし"
    judged = {0: "終値条件を満たした", 1: "待つ"}.get(row["group"], STATUS.get(row["status"], row["status"]))
    if row["group"] == 0 and row.get("hard_fill"):
        judged = "条件達成・届きにくい（候補外）"
    if row["group"] == 0 and row.get("still"):
        judged = "条件達成・ほとんど動かない（候補外）"
    if row["group"] == 1 and is_candidate(row):
        judged = f"先に指値を置く（20日平均まであと{row['gap_pct']:.1f}%）"
    if row["group"] in (0, 1) and row.get("wide"):
        judged = "条件達成・値動き大（別の表へ）" if row["group"] == 0 else "待つ（値動き大）"
    if row["group"] in (0, 1) and row.get("waiting"):
        judged = f"見送り（{row['waiting']}）"
    if row.get("earnings_in_plan"):
        judged += "（保有中に決算）"
    elif row.get("earnings_through"):
        judged += "（保有中に決算・またぐ前提）"
    return "やめる条件に当たった" if row["cancel"] else judged


def results_text(row):
    if not row.get("next_earnings"):
        return "—"
    return f"{row['next_earnings']}（{'会社発表' if row.get('earnings_announced') else '推定'}）"


def option_text(x):
    return "終値と同じ" if x["depth_pct"] < 0.05 else f"−{x['depth_pct']:.1f}%"


def fill_text(x):
    return "—" if x["fill_pct"] is None else f"{x['fill_pct']}%"


def buy_table(numbered):
    """The candidates, narrow enough for the page: the stock, its verdict and close in one cell, a row per buy limit."""
    plans = [r["plan"] for _, r in numbered]
    stops = [p["stop_pct"] for p in plans]
    stop = max(stops, key=stops.count, default=-3.0)  # the plan most of them share names the column
    heads = [f"{share // 10}割で届く<br>売値" + ("（標準）" if share == BEST_SHARE else "")
             + f"<br>全銘柄計<br>当日{REACH_DAY1[share]}%<br>3日目まで{REACH_DAY3[share]}%" for share in REACH_MULTIPLES["目安"]]
    out = ["| 銘柄 | 買いの指値<br>（終値から） | この銘柄が<br>指値まで<br>下げた日 | " + " | ".join(heads)
           + f" | 損切り<br>−{-TIGHT_STOP:g}%<br>この銘柄 | 損切り<br>−{-stop:g}%（基本）<br>この銘柄 |",
           "|" + " --- |" * 8]
    for n, r in numbered:
        kind = type_text(r)
        start = f"| **{n} {label(r)}**<br>{verdict(r)}<br>{kind + '<br>' if kind else ''}終値 {yen(r['close'])}円{best_pair(r)}"
        for x in r["options"]:
            bold = "**" if x["name"] == "目安" else ""
            over = "<br>100株は上限超え" if r["max_yen"] and x["price"] * 100 > r["max_yen"] else ""
            cells = sell_cells(x, r["plan"], stop)
            out.append(f"{start} | {bold}{x['name']} {yen(x['price'])}円{bold}<br>{option_text(x)}{over} | {fill_text(x)} | "
                       f"{' | '.join(cells)} |")
    return out if numbered else out + ["| 該当なし" + " | —" * 7 + " |"]


def rest_table(numbered):
    """The other stocks of the list, a row each, with the suggested limit for reference."""
    out = ["| 順 | 銘柄 | 判定 | 終値 | 参考の指値（終値から） | 届いた割合 |", "|" + " --- |" * 6]
    for n, r in numbered:
        x = next((x for x in r.get("options") or [] if x["name"] == "目安"), None)
        shown = x if r["close"] is not None and r["group"] in (0, 1) and not r.get("wide") else None
        close = "—" if r["close"] is None else f"{yen(r['close'])}円"
        limit = f"{yen(x['price'])}円（{option_text(x)}） | {fill_text(x)}" if shown else "— | —"
        kind = type_text(r)
        out.append(f"| {n} | {label(r)} | {verdict(r)}{'<br>' + kind if kind else ''} | {close} | {limit} |")
    return out


def best_pair(row):
    """The standard purchase and sale of a candidate. No share is shown for the pair: the buy share is the stock's own
    and the sell share belongs to all stocks together, so their product would be nobody's."""
    x = next((x for x in row["options"] if x["name"] == "目安"), None)
    if x is None or not x["sells"]:
        return ""
    return f"<br>標準の注文例<br>買い {yen(x['price'])}円<br>売り {yen(x['sells'][BEST_SHARE])}円"


def sell_cells(option, plan, stop):
    """The three sell limits with their distance from the purchase, and the two stops over their past share; a stock with its
    own plan shows that plan's target instead, whose reach was not measured."""
    cells = []
    for share_pct in REACH_MULTIPLES["目安"]:
        bold = "**" if share_pct == BEST_SHARE else ""
        if option["sells"]:
            price = option["sells"][share_pct]
            cells.append(f"{bold}{yen(price)}円{bold}<br>+{100 * (price / option['price'] - 1):.1f}%")
        elif bold and option.get("target") is not None:
            cells.append(f"**{yen(option['target'])}円**<br>自分の決まり +{plan['target_pct']:g}%")
        else:
            cells.append("—")
    own = f"（−{-plan['stop_pct']:g}%）" if plan["stop_pct"] != stop else ""
    tight = option["tight"]
    return cells + [f"{yen(tight['price'])}円<br>{stopped(tight['exits'])}",
                    f"**{yen(option['stop'])}円**{own}<br>{stopped(option['exits'])}"]


def ordered(rows):
    """The candidates first (conditions met, then nearly met), then the rest by group."""
    by_group = [r for group in (0, 1, 2, 3) for r in rows if r["group"] == group]
    return sorted(by_group, key=lambda r: not is_candidate(r))


def span(low, high, text, unit):
    """``low〜high`` and the unit, the number once when both read the same."""
    low, high = text(min(low, high)), text(max(low, high))
    return (low if low == high else f"{low}〜{high}") + unit


def sim_section(rows):
    """One block of rows per candidate: a row per buy limit, a column per sell limit."""
    out = ["## 指値ごとのシミュレーション（過去60日で買えていたら）", "",
           "買い注文の候補を、買いの指値ごとに過去60日で試した結果です。**買った後に−2%以上下がった割合が低い順**に並べています"
           "（候補の順番とは別です）。", ""]
    found = []
    for r in ordered(rows):
        if not is_candidate(r):
            continue
        base = next((sim for name, _, sim in r["sims"] if name == "目安"), None)
        if base:
            found.append((base["drop"] / base["fills"], r))
    out += ["| 銘柄 | 買いの指値<br>（買えた回数） | 買った後<br>−2%以上<br>下がった割合 | "
            + " | ".join(f"+{pct:g}%<br>で売る" for pct in SIM_TARGETS) + f" | 100株の損益<br>（+{SIM_BASE:g}%で売る） |",
            "|" + " --- |" * (4 + len(SIM_TARGETS))]
    if not found:
        out.append("| 該当なし" + " | —" * (3 + len(SIM_TARGETS)) + " |")
    for _, r in sorted(found, key=lambda x: x[0]):
        for name, limit, sim in r["sims"]:
            if sim is None:
                continue
            bold = "**" if name == "目安" else ""
            cells = [f"{yen(tick_floor(limit['price'] * (1 + pct / 100)))}円<br>"
                     + span(*(100 * h / sim["fills"] for h in sim["targets"][pct]["hits"]), lambda v: f"{v:.0f}", "%")
                     for pct in SIM_TARGETS]
            gain = span(*(100 * m for m in sim["targets"][SIM_BASE]["mean"]),
                        lambda v: f"{v:+,.0f}".replace("-", "−"), "円").replace("〜", "〜<br>")
            out.append(f"| {label(r)} | {bold}{name} {yen(limit['price'])}円{bold}<br>{sim['fills']}/{sim['days']}回 | "
                       f"{100 * sim['drop'] / sim['fills']:.0f}% | {' | '.join(cells)} | {gain} |")
    return out + [
        "",
        "「で売る」の列は、売る値段と、損切りより先にそこへ届いた割合（実現率）です。届かなければ、損切りか期限の引け（標準は3営業日目）で売ったとして数えます。右端は1回あたりの平均です。",
        "幅があるのは、買った日の高値が買う前か後か、日足では分からないためです。**悪い方の数字を基準に**見てください。",
        "過去（2017〜2026年の既に見たデータ）では、「下がりにくさ」はその後も続きやすく、下がりにくい組は1回の平均も上でした。"
        "「実現率の高さ」で選んでも、その後の差はほとんどありませんでした。下がりにくい組でも平均はほぼ0で、利益が出る証明ではありません。",
        ""]


def deep_refusal(r):
    """Why a wide mover gets no deep limit, or None."""
    return (r["waiting"] if r.get("waiting") else "買う条件の前" if r["group"] == 1
            else "20日平均より上" if r["sma20"] is None or r["close"] >= r["sma20"]
            else "指値を出せない" if r["deep"] is None else "金額の上限超え" if r["deep_over_yen"] else None)


def deep_choice(rows):
    return [r for r in ordered(rows) if r["group"] in (0, 1) and r.get("wide") and not deep_refusal(r)]


def deep_section(rows):
    """The stocks that move 3% or more a day: which of them suit one deep limit sold the same day, and what followed
    such purchases in the past."""
    out = ["## 深い指値・当日売り（値動きの大きい銘柄）", "",
           f"1日の値幅が平均3%以上のリスクが高い銘柄は、終値の−{100 * DEEP_DEPTH:g}%の指値だけを候補にします。"
           f"保有の枠・現金・注文数は普通の注文と同じものを使い、その中で**最大{DEEP_MAX}銘柄**まで（今日出せるかは一番上の「今日のまとめ」）。**買えたら、その日の引けで売ります**。", ""]
    found = [r for r in ordered(rows) if r["group"] in (0, 1) and r.get("wide")]
    if not found:
        return out + ["今日の該当はありません。", ""]
    after = [f"{'さらに−' if pct < 0 else '+'}{100 * abs(pct):g}%<br>当日{day}%・3日{three}%" for pct, day, three in DEEP_AFTER]
    out += [f"| 銘柄 | 判定 | 深い指値<br>（終値から） | 届いた<br>割合 | {' | '.join(after)} |", "|" + " --- |" * (4 + len(after))]
    chosen = 0
    for r in found:
        deep, stock = r["deep"], f"{label(r)}<br>終値 {yen(r['close'])}円<br>値幅 {r['range_pct']:.1f}%"
        why = deep_refusal(r)
        if why:
            out.append(f"| {stock} | 見送り<br>{why}" + " | —" * (2 + len(after)) + " |")
            continue
        use = chosen < DEEP_MAX
        chosen += use
        stop = (r.get("cancel_terms") or {}).get("below")
        note = f"<br>監視をやめる{yen(stop)}円より下" if stop and deep["price"] < stop else ""
        prices = " | ".join(f"{yen(tick_floor(round(deep['price'] * (1 + pct), 6)))}円" for pct, _, _ in DEEP_AFTER)
        fill = "—" if deep["fill"] is None else f"{100 * deep['fill']:.0f}%"
        out.append(f"| {stock} | {'**条件を満たす**' if use else '控え'}{note} | **{yen(deep['price'])}円**<br>"
                   f"−{deep['depth_pct']:.1f}% | {fill} | {prices} |")
    return out + [
        "",
        "- **候補にする条件** 買う条件を満たし、終値が20日平均より下の銘柄だけです。20日平均より上の銘柄は、過去に同じ買い方をしても利益がほぼ出ていません。",
        "- **表の見方** 右の4列は、深い指値で買えた場合の値段と、過去にそこまで動いた割合です。「当日」は、上がる方は引け値、下がる方は安値で数えています。"
        "「3日」は3営業日以内に一度でも届いた割合で、同じ取引が上と下の両方に入ることがあります。銘柄ごとではなく、似た銘柄全体の数字です（2つの期間の悪い方）。",
        "- **戻らなかった場合** 3日以内に一度も買値を上回らず、−5%以下まで下げたのは13〜14%でした。",
        "- **買えたら** その日の引けで必ず売ります（引成）。翌日に持ち越しません。約定に気づけない日は注文を置きません。"
        "3日持つと戻る回数は増えますが、相場全体の急落の日を除くと平均はほぼ0で、20回に1回は−13%以上の損でした。",
        "- **取り消す** 朝と約定後に開示を確かめ、決算・下方修正などの悪い材料が出ていたら取り消します（約定後なら引けを待たずに売るか判断します）。",
        "- **過去の数字** 2017〜2026年の既に見たデータで、利益予想が前期以上・下方修正なしの銘柄の集計です。約定は4〜10%の日。"
        "当日の引けで売ると1回平均 +0.3〜+0.5%、20回に1回は−6%以上の損（損切りの逆指値なしで計算）。正式な検証ではなく、偶然の可能性があります。",
        ""]


def is_long(row):
    """A plan held for months through the results (``through_earnings``): its own table and selling terms."""
    return (row.get("plan") or {}).get("through_earnings") is True


def long_section(numbered):
    """The stocks held for months: one limit at the user's price, the stop, the last session and the results date."""
    out = ["## 数か月持つ銘柄（決算をまたぐ前提）", "",
           "自分で決めた買う値段で1本だけ指値を置き、利益確定は置かずに、損切りの逆指値と期限で売る銘柄です。"
           "**「終値条件を満たした」の銘柄だけが注文の候補**で、出せる数は一番上の「今日のまとめ」です。「待つ」の指値は参考値で、まだ注文しません。", "",
           "| 順 | 銘柄 | 判定 | 終値 | 買いの指値<br>（終値から） | 指値まで<br>下げた日 | 損切りの<br>逆指値 | 期限 | 次の決算 |",
           "|" + " --- |" * 9]
    for n, r in numbered:
        x = next((x for x in r.get("options") or [] if x["name"] == "目安"), None)
        close = "—" if r["close"] is None else f"{yen(r['close'])}円"
        if x is None:
            limit, fill, stop = "—", "—", "—"
        else:
            bold = "**" if is_candidate(r) else ""
            over = "<br>100株は上限超え" if r.get("max_yen") and x["price"] * 100 > r["max_yen"] else ""
            limit = f"{bold}{yen(x['price'])}円{bold}<br>{option_text(x)}{over}"
            fill, stop = fill_text(x), f"{yen(x['stop'])}円<br>−{-r['plan']['stop_pct']:g}%"
        kind = type_text(r)
        out.append(f"| {n} | {label(r)} | {verdict(r)}{'<br>' + kind if kind else ''} | {close} | {limit} | {fill} | {stop} | "
                   f"{r['plan']['max_sessions']}営業日目の引け | {results_text(r)} |")
    stops = sorted({-r["plan"]["stop_pct"] for _, r in numbered})
    days = sorted({r["plan"]["max_sessions"] for _, r in numbered})
    stop = "・".join(f"−{v:g}%" for v in stops)
    hold = "・".join(f"{v}" for v in days)
    return out + [
        "",
        "- **指値** 自分で決めた買う値段（「○円以下」、または「○日平均より下」のその平均の値段）です。終値の方が低ければ終値にします。"
        "「指値まで下げた日」は、過去60営業日でその値段まで安値が下げた日の割合で、買えるかどうかの目安です。",
        "- **買う条件は終値で判定します。** 日中にその値段まで下げても、終値で条件を満たすまでは注文の候補になりません。",
        "",
        "### 買えた後の売り方（数か月持つ銘柄）", "",
        f"1. **買えたらすぐ** 損切りの逆指値（買えた値段の{stop}）を置く。利益確定の指値は置かない。",
        f"2. **期限** 買った日を1日目と数え、{hold}営業日目の引けで売る（引成）。それまでに損切りに届いたら、そこで売り終わり。",
        "3. **決算** 持ったまま迎える。決算の翌日に大きく動くことがある。**逆指値は、翌朝に大きく下げて始まると、その値段より下で売れる**。",
        "4. **毎朝** 開示を確かめる。表の下の「やめる理由」（下方修正・減益に転じる・悪い開示）に当たったら、期限を待たずに売る。"
        "読んでも良し悪しを判断できない開示も、悪い開示と同じ扱いにする。",
        "5. **買えていない注文** その日で終わり。翌日は新しいページの指値で置き直す。",
        "",
        "これらの銘柄は、Claude と GPT が今の社会の情勢や会社の動きから主観で選び、互いにレビューし、財務のデータで外したものです"
        "（docs/analysis/thematic/subjective-2026-12-26）。過去のデータで成績を確かめた選び方ではありません。"
        "3・6・12か月後に、TOPIX連動（1306）と比べて採点します（最初は2027年3月下旬）。",
        ""]


def body(rows, market=(), history=()):
    order = ordered(rows)
    numbered = list(enumerate(order, 1))
    months = [(n, r) for n, r in numbered if is_long(r)]
    swing = [(n, r) for n, r in numbered if not is_long(r)]
    out = list(market) + (long_section(months) if months else [])
    if swing:
        out += swing_section(swing, [r for _, r in swing])
    out += [
        "## 買う条件・やめる理由・メモ", "",
        "| 銘柄 | 買う条件（終値で判定） | 監視をやめる値段・期限 | やめる理由（朝に確かめる） | 次の決算 | メモ |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in order:
        conds = "・".join(f"{c['label']}{'（済）' if c['met'] else '（まだ）'}" for c in r["conditions"]) or "—"
        breaks = "／".join(r["breaks"]) or "—"
        extra = [f"開示：{d.get('title') or d}" for d in r["disclosures"][:2]]
        note = "。".join([type_text(r), r.get("note") or ""] + extra).strip("。") or "—"
        terms = r.get("cancel_terms") or {}
        stop = "・".join(x for x in (f"終値 {yen(terms['below'])}円割れ" if terms.get("below") else "",
                                     f"{terms['until']} まで" if terms.get("until") else "") if x) or "—"
        out.append(f"| {label(r)} | {cell(conds)} | {cell(stop)} | {cell(breaks)} | {results_text(r)} | {cell(note)} |")
    if swing:
        out += ["", "## 指値ごとの届きやすさ", ""]
        priced = [r for _, r in swing if r.get("levels")]
        if priced:
            out += ["過去60営業日で、翌日安値が同じ値下がり幅で設定した指値を下回った割合です。同値の日は集計から外しています。", "",
                    "| 銘柄 | " + " | ".join(f"終値 −{100 * d:g}%" for d in DEPTHS) + " | 20日平均 | 20日の安値 |",
                    "| --- | " + " | ".join("---" for _ in DEPTHS) + " | --- | --- |"]
            for r in priced:
                levels = " | ".join(f"{yen(lv['price'])}円・{lv['fill_pct']}%" if lv["fill_pct"] is not None
                                    else f"{yen(lv['price'])}円" for lv in r["levels"])
                sma = f"{yen(r['sma20'])}円" if r["sma20"] else "—"
                low = f"{yen(r['low20'])}円" if r["low20"] else "—"
                out.append(f"| {label(r)} | {levels} | {sma} | {low} |")
        else:
            out.append("到達率を表示できる銘柄はありません。")
    if history:
        out += ["", *history]
    return out + (["", f"注：{NOTE}"] if swing else [])


def swing_section(numbered, rows):
    """The 1-3 session stocks: the candidates with their limits and sells, the rest, the notes, the selling terms and
    the deep limits."""
    rest = [(n, r) for n, r in numbered if not is_candidate(r)]
    out = ["## 買い候補の銘柄と指値", "",
                          "**並びは「下がりにくい順」で、もうかりやすい順ではありません**（自分で入れた銘柄と、条件の手前の銘柄はその後）。"
                          "ここは候補の一覧で、全部は注文しません。出せる注文の数は一番上の「今日のまとめ」です。", "",
                          *buy_table([(n, r) for n, r in numbered if is_candidate(r)]), ""]
    if rest:
        out += [f"**今は買い注文を置かない{len(rest)}銘柄**", "", *rest_table(rest), ""]
    out += [
        f"「先に指値を置く」は、終値が20日平均の下に来るのを待っている銘柄のうち、あと{100 * NEAR_MAX:g}%以内のものです。"
        "指値は20日平均より上にしないので、買えた時点で平均を下回っています。買える機会を増やすためのもので、成績が良くなる証明はありません。",
        "「終値条件を満たした」は、買う条件を終値で満たしたという意味だけで、注文してよいという意味ではありません。注文は、保有枠・現金・出ている注文・開示を確かめた「今日のまとめ」の「新しい買い」の数だけです。",
        "候補の銘柄は、買いの指値ごとに「上げる・目安・下げる」の行があります（20日平均を超える「上げる」は出しません）。**1銘柄で置く買い注文はどれか1つ**で、迷ったら「目安」です。",
        "「目安」は過去60日で30%以上届いた中で一番安い値段です。届いた割合が25%未満（または不明）の銘柄は「届きにくい」とし、1日の値幅（高値と安値の差、20日平均）が0.5%未満の銘柄とともに候補から外します。",
        "「上げる」は、届かずに終わるより買いたい朝のための1段浅い指値（終値より上にはしない）と、過去60日で届いた割合です。"
        "届きやすくなる代わりに高く買い、平均が良くなるかは検証していません。",
        "「下げる」は、約定しなくてもよいので安く買いたい日のための1段深い指値と、過去60日で届いた割合です。"
        "安く買えますが約定は減り、過去の日足では深くしても1回平均はほぼ変わりませんでした。",
        "銘柄は、予想ROEと会社の利益予想の修正が良い半分と、急に下がることが少ない半分の両方に入るものから、下がりにくい順に選びます（ご自分で入れた銘柄は除く）。"
        "「下がる型」（C 期待の剥落・D 市況の下り・E 赤字）の銘柄は自動では選びません。2018〜2025年（既に見たデータ）では、3日以内に−3%へ触れた割合が型のない銘柄の38%に対して54〜71%でした。"
        "「荒い型」（F テーマの急騰後：1か月で+50%以上、売買代金が3倍以上、利益の裏付けなし）も自動では選びません。2つの期間で、3日以内に−3%へ触れた割合が73〜77%（全体は37〜38%）でした。"
        "ご自分で入れた銘柄は外さず、型だけ示します。「上がる型 A」は6〜12か月で安定せず、3日では差がなかったので、並び順には使っていません。",
        "下の表の「待つ」の指値は参考値で、まだ注文しません。終値条件を満たした日の終値で計算し直します。",
        "1日の値幅が平均3%以上の銘柄には、ここでは指値を出しません。下の「深い指値・当日売り」の表に、候補か見送りかを出します。",
        "**割合は2種類あります。**「この銘柄が指値まで下げた日」は、その銘柄だけの過去60日の割合です。青い列の見出しの％は「全銘柄計」で、買えた後に売値へ届いた割合を全銘柄まとめて数えたものです。"
        "数え方の違う2つなので、掛けてもその銘柄の勝率や利益の確率にはなりません。",
        "赤い列の％は終値から、青い列の％は買えた値段（その行の買いの指値）から見たものです。",
        "**「5割・3割・1割で届く売値」**の5割・3割・1割は、買った日のうちに、損切りより先にその値段へ届く割合です。過去約2年に同じ選び方で買えた取引を分足で追い、"
        "その銘柄の1日の値幅（20日平均）に合わせて決めました。よく動く銘柄ほど高い値段になります。"
        "2025年までの取引で作った売値は、2026年の取引でも5割が49〜51%、3割が28〜29%、1割が7〜9%届きました（mini-swing-v10）。",
        "**見出しの「当日」と「3日目まで」**は、−3%の損切りより先に、その売値へ届いた割合です（買った日を1日目と数えます）。同じ選び方で「目安」の指値で買えた1,573回全体の数字です。"
        "「上げる」「下げる」の行では0〜4ポイントほど違います。3日目までの数字は既に見たデータの集計で、検証ではありません。",
        "**「標準の注文例」**は、「目安」の指値で買い、「5割で届く売値」で売る組み合わせです。"
        "届きやすい売値ほど勝つ回数は増えますが1回の利益は小さく、どの売値でも平均はほぼ0でした。一番もうかる組み合わせという意味ではありません。",
        "利益確定は3つのうち1つだけを選び、損切りの逆指値と一緒に置きます。損切りも2つのうち1つで、迷ったら「基本」です。"
        "寄付きで指値より安く買えたら、売値は青い列の％を、買えた値段に足して計算し直します。",
        "損切りの「過去19回中 2回 損切り」は、その銘柄の過去60日で、その行の深さの指値で買えた19回のうち、2回は損切りで終わったという意味です。"
        "**隣の標準の売値（5割で届く売値。当時の値幅で計算）と同じ利益確定・同じ期限で数えています**（自分で決めた売りの条件の銘柄は、その条件）。"
        "「1〜2回」のように幅があるのは、同じ日に売値と損切りの両方へ届き、日足ではどちらが先か分からない回があるためです。回数が少ないので、0回でも起きないという意味ではありません。"
        f"全銘柄をまとめた1,573回では、売れたかどうかに関係なく、3日目までに−2%へ{TOUCHED[-2.0][1]}%、−3%へ{TOUCHED[-3.0][1]}%が触れました。"
        "当日の引けで売る場合の平均の損益は、−2%で切っても−3%とほぼ同じでした。3日待つ場合の−2%は、平均を測っていません。",
        "",
        *(sim_section(rows) if SIM_SECTION else ()),
        *SELL_GUIDE,
        *deep_section(rows),
    ]
    return out


def lines(day, rows, slots_free=None, market=(), made_line=None, next_sessions=None, history=(),
          news=None, crash=None, surge=None, banner=(), today=()):
    """``today`` is the section of the stocks held and that of the day's orders: what to do comes before what to read."""
    head = ([made_line, ""] if made_line else []) + list(banner)
    return [f"# 監視リスト：今日の注文案と候補（{day} の終値）", ""] + head + list(today) \
        + ["## この版の前提", "", lead(day, rows, slots_free, next_sessions, news, crash, surge), ""] + crash_section(rows, crash) \
        + surge_section(surge) + body(rows, market, history)


def current_rows(report, watchlist_path, bars, day, supply_root="data/supply", dates=None, until=None):
    """The check's rows for the stocks still watched, plus a row judged here for each one added after the check.

    The added ones are judged on the cached daily closes (``watchlist.evaluate``); their next results date is
    estimated from the cached financial summaries, which may be two sessions behind. ``dates``
    (``earnings_dates.Dates``) puts the date the company has announced by now in place of every row's estimate.
    """
    from . import watchlist as watch
    from .earnings_dates import plan_flags

    rules, entries = watch.load(watchlist_path)
    # An entry added after the close but before the session the page orders for (``until``) is on that session's page.
    active = [e for e in entries if e.removed_on is None and e.added_on <= (until or day)]
    by_code = {r["code"]: r for r in report["watchlist"]["entries"]}
    held = {p["code"] for p in report.get("positions", []) if not p.get("sold_on")}
    slots = report["watchlist"].get("slots_free")
    rows = []
    for e in active:
        if e.code in by_code:
            row = by_code[e.code]  # the selling terms are the list's: they may have changed since the check
            row = dict(row, plan=dict(e.plan))
            if dates is not None:
                estimate = date.fromisoformat(row["next_earnings"]) if row.get("next_earnings") else None
                found = dates.apply(e.code, dict(estimated_date=estimate))
                if found.get("basis") == "announced":
                    row.update(next_earnings=str(found["estimated_date"]), earnings_announced=True,
                               **plan_flags(found, day, e.plan))
            rows.append(row)
            continue
        closes = [(b[0], b[5], b[4]) for b in bars.get(e.code, [])]
        earnings = earnings_from_cache(supply_root, e.code, day)
        free = None if rules["max_names"] is None else slots or 0
        rows.append(watch.evaluate(e, day, closes, free, held, dates.apply(e.code, earnings) if dates else earnings,
                                   (), rules["max_shares"], rules["max_yen"]))
    return rows


def earnings_from_cache(supply_root, code, day, days=400):
    from . import supply_data
    from .jquants import JQuantsMarketData
    from .valuation import next_earnings

    reports = []
    for n in range(days):
        rows = supply_data.read(supply_root, "fins_summary", day - timedelta(days=n)) or []
        for r in rows:
            if r.get("Code") == code and "FinancialStatements" in (r.get("DocType") or ""):
                try:
                    reports.append(JQuantsMarketData.parse_summary(r))
                except Exception:  # noqa: BLE001 - a malformed row only loses the estimate
                    continue
    return next_earnings(reports, day) if reports else None


REACHED = ("plan_target", "plan_target_limit", "plan_stop", "plan_stop_order", "sell_rule", "price_missing")


def disclosure_checks(checked, missing=()):
    """What the disclosures still ask before an order (the morning's check is the user's rule, 2026-12-19)."""
    if checked is None:
        return ["朝の開示確認がまだです（取引日の7:00と8:40に自動で確認）"]
    checks = []
    if checked["status"] != "ok":
        checks.append("今朝の開示を確認できていません。TDnetを自分で確かめるまで注文しない")
    if missing:
        checks.append("開示未確認の銘柄 " + "・".join(sorted(missing)) + "。開示を再確認するまで注文しない")
    return checks


def book_now(report, holdings_path, broker_dir):
    """``(open positions, orders, day of the newest CSV, discrepancies, all held codes)``: the user's files as they are now, or
    the report's positions when no holdings file is given."""
    from . import holdings, trade_log

    if holdings_path and Path(holdings_path).exists():
        positions = [p for p in holdings.load(holdings_path)[1] if p.sold_on is None]
    else:
        positions = [holdings.Position.from_json(dict({k: p.get(k) for k in ("code", "name", "shares", "bought_on", "plan")},
                                                      price=p.get("entry_adjusted")))
                     for p in report.get("positions", []) if not p.get("sold_on")]
    orders, files = trade_log.load(broker_dir) if broker_dir else ([], [])
    held = {p.code[:4] for p in positions}
    broker_held = trade_log.match(orders)[1]
    unknown = [f"{p['name']}（{p['code'][:4]}）" for p in broker_held if p["code"][:4] not in held]
    gaps = [f"注文CSVでは{'・'.join(unknown)}も保有中です。アプリの保有の記録と合っていません"] if unknown else []
    for p in broker_held:
        code = p["code"][:4]
        shares = sum(x.shares for x in positions if x.code[:4] == code)
        if shares and shares != p["shares"]:
            gaps.append(f"{code}の株数が注文CSVと保有記録で違います（{p['shares']:g}株・{shares}株）")
    held.update(p["code"][:4] for p in broker_held)
    return positions, orders, max((trade_log.file_day(f) for f in files), default=None), gaps, held


def make(reports_dir, watchlist_path, cache, day, out_dir, supply_root="data/supply", made=None, next_sessions=None,
         dates=None, holdings_path=None, broker_dir=None, funds_path=None, sessions=None, fetch=None):
    """Write ``<out_dir>/<day>.md`` (the page) and ``<day>-doc.md`` (the same without its title, for the doc).

    ``holdings_path``, ``broker_dir`` (the order CSVs) and ``funds_path`` are the user's files as they are now;
    ``sessions`` the trading days from the oldest purchase on, ``next_sessions`` those after ``day``. With ``fetch``,
    an evening page made after the next US session closed shows that session before the morning check runs."""
    day = date.fromisoformat(str(day))
    report = json.loads((Path(reports_dir) / f"{day}.json").read_text(encoding="utf-8"))
    entries = json.loads(Path(watchlist_path).read_text(encoding="utf-8")).get("entries", [])
    codes = sorted({r["code"] for r in report["watchlist"]["entries"]}
                   | {e["code"] for e in entries if not e.get("removed_on")})
    bars = recent_bars(cache, codes, day)
    from . import watchlist as watch
    from .holdings import ACTIONS

    positions, orders, csv_day, gaps, held_codes = book_now(report, holdings_path, broker_dir)
    rules = watch.load(watchlist_path)[0]
    slots = None if rules["max_names"] is None else max(0, rules["max_names"] - len(held_codes))
    found = current_rows(report, watchlist_path, bars, day, supply_root, dates,
                         until=next_sessions[0] if next_sessions else None)
    for row in found:  # a purchase or sale recorded after the evening check changes who is held and whether a slot is free
        if LIST_IGNORES_HOLDINGS:
            if row["status"] in ("held", "buy", "buy_no_slot"):
                met = [c["met"] for c in row.get("conditions", [])]
                row["status"] = "data_short" if None in met else "buy" if all(met) else "wait"
        elif row["code"][:4] in held_codes:
            row["status"] = "held"
        elif row["status"] in ("buy", "buy_no_slot"):
            row["status"] = "buy" if slots is None or slots > 0 else "buy_no_slot"
    live = dict(report, watchlist=dict(report["watchlist"], entries=found))
    active = [e for e in entries if not e.get("removed_on")]
    top = daily_picks.load(reports_dir, day) or {}
    from . import watch_fill

    chosen = watch_fill.selection_path(reports_dir, day)
    saved = json.loads(chosen.read_text(encoding="utf-8")) if chosen.exists() else {}
    ranked = saved["rows"] if saved else \
        [dict(code=r["code"], rank=r["place"]) for r in top.get("entries", []) + top.get("reserve", [])]
    checked = morning_news.for_session(reports_dir, day)
    rows = build(live, active, bars, {r["code"]: r["rank"] for r in ranked},
                 lambda code: morning_news.reason(checked, report, code))
    for row in rows:  # the types the evening's selection judged (``watch_fill``); none on a page made without it
        row["types"] = saved.get("types", {}).get(row["code"], [])
    from . import watch_market

    found = watch_market.sectors(supply_root, day)
    preopen = watch_market.next_preopen(reports_dir, day)
    from .market import JAPAN
    from .files import publish

    made = made or datetime.now(JAPAN.timezone)
    early = watch_market.overnight(fetch, next_sessions[0], made) if fetch and preopen is None and next_sessions else None
    market = morning_news.lines(checked) + watch_market.lines(report.get("market"), preopen,
                                                              next_sessions[0] if next_sessions else None, early)
    history = watch_market.sensitivity(watch_market.response(), ordered(rows), found.get, label)
    order_day = next_sessions[0] if next_sessions else None
    made_line = stamp(made, preopen or checked, order_day)
    target = Path(out_dir) / f"{day}.md"
    crash = watch_market.crash(preopen, order_day)
    values = {(p["code"], p["bought_on"], p["shares"]): p.get("value_yen") for p in report.get("positions", [])}
    worth = lambda p: values.get((p.code, str(p.bought_on), p.shares)) or (float(p.price * p.shares) if p.price is not None else None)
    held = [(p.code, worth(p)) for p in positions]
    held.extend((code, None) for code in sorted(held_codes - {p.code[:4] for p in positions}))
    plan = order_plan.make(offers(rows, crash), rules, held,
                           order_plan.live_buys(orders, order_day or day), order_plan.load_funds(funds_path) if funds_path else None,
                           day, order_day, made, CRASH_FILLS if crash is not None else None, gaps,
                           purchases=order_plan.purchase_snapshot(orders, positions, order_day) if order_day else None)
    touched = [f"{held_today.label(p['name'], p['code'])}：{ACTIONS[a]}" for p in report.get("positions", [])
               for a in p.get("alerts", []) if a in REACHED and p["code"] in {x.code for x in positions}]
    cards = held_today.cards(positions, order_day, sessions, orders, csv_day)
    wanted = held_codes | {e["code"][:4] for e in active}
    missing = wanted - set(checked["codes"]) if checked else set()
    if checked:
        missing.update(held_codes.intersection(checked["unread"]))
        missing.update(held_codes - set(checked["held"]))
    checks = disclosure_checks(checked, missing)
    today = ["## 今日のまとめ", "", held_today.digest(cards, gaps), *order_plan.digest(plan, checks), ""]
    if ORDER_SECTIONS:
        today += held_today.lines(cards, order_day, [*gaps, *touched]) \
            + order_plan.lines(plan, short_day(order_day) if order_day else "注文日は未確認",
                               new_deadline(plan["orders"], next_sessions), checks)

    rendered = lines(day, rows, NO_CAP if rules["max_names"] is None else slots, market, made_line, next_sessions, history,
                     morning_news.summary(checked), crash, watch_market.surge(preopen, order_day),
                     morning_news.banner(checked, report, next_sessions, wanted, missing), today)
    publish(target, "\n".join(rendered) + "\n")
    publish(Path(out_dir) / f"{day}-doc.md", "\n".join(rendered[2:]) + "\n")
    publish(Path(out_dir) / f"{day}-limits.json", json.dumps(limits(day, rows), ensure_ascii=False, indent=1) + "\n")
    return target


def limits(day, rows):
    """The page's limits in page order, for the tab of the price now (``live_prices``)."""
    def sells(r):
        x = next((x for x in r.get("options") or [] if x["name"] == "目安"), None)
        if x is None:
            return None, None
        return (x["sells"].get(BEST_SHARE) if x["sells"] else x.get("target")), x.get("stop")

    out = []
    for r in ordered(rows):
        target, stop = sells(r)
        deep = r.get("deep") or {}
        out.append(dict(code=r["code"], name=label(r), status=r["status"], group=r["group"], close=r.get("close"),
                        limit=(r.get("pick") or {}).get("price"), target=target, stop=stop,
                        verdict=verdict(r), candidate=is_candidate(r), cancel=bool(r.get("cancel")),
                        waiting=r.get("waiting"), wide=bool(r.get("wide")), range_pct=r.get("range_pct"),
                        deep=deep.get("price"), deep_stop=plan_prices(deep["price"], r["plan"])[1] if deep else None,
                        max_yen=r.get("max_yen"), next_earnings=r.get("next_earnings"),
                        earnings_in_plan=bool(r.get("earnings_in_plan")), long=is_long(r)))
    return dict(day=str(day), rows=out)
