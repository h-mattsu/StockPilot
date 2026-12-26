"""Stocks of the watchlist to buy at the close by the user's own way (the user, 2026-12-24), a tab of the watchlist doc.

The way is V1 of docs/analysis/close-small-target (protocol-v2 amendment 1): on a day the market (the TOPIX ETF 1306)
is above -1%, a candidate of the evening page whose 20-day range is at most the median of the page's stocks and that
is 0..2% under the last close is bought at the close; it is sold by a limit at its median gap-up of the last 60
sessions (kept until it fills) and by a -3% stop. On data already seen it was about 0 on average (-0.01%/+0.02% in
the two test periods), with its worst loss -9.6% against -22.6% of buying every candidate. The stocks are put in the
order of how often they opened higher in the last 60 sessions, which the user asked for, though that share hardly
tells tomorrow's open (an exploratory count of 2017-12..2026-11, seen data: about 50% of the candidates opened higher
whatever their share, 51-52% for the third with the highest share). Keeping only the half that reached the sell
price more often in the past was no better either (protocol-v3, -0.09% in 2022..2024-12), so the order stays. Every 15 minutes in the session with the tab of
the price now (``daily_record.py --intraday-page``), from Yahoo's prices about 20 minutes late.
"""

from datetime import date, datetime, timedelta
import json
from math import ceil
from pathlib import Path
from statistics import fmean, median

from .files import publish
from .live_prices import MARKET, limits_file, quote, yahoo_get, pct, yen

MARKET_FLOOR = -0.01  # no purchase on a day the market is at or under -1%
FALL = (-0.02, 0.0)  # the stock's move of the day, from the last close
STOP = -0.03
GAPS, RANGE = 60, 20  # sessions of the gap-ups and of the daily range
EARNINGS_SOON = timedelta(days=7)


def history(swing_root, codes, today):
    """{code: dict(rate, median_gap, range)} from the bars of the sessions before ``today``: the share of the last 60
    sessions that opened over the previous close, the median of those gap-ups, the mean daily range of the last 20."""
    from . import swing_data

    sessions, bars, _, _ = swing_data.load(swing_root, today - timedelta(days=130), today - timedelta(days=1))
    seen = {c: [] for c in codes}
    for _, b in bars():
        for c in codes:
            x = b.get(c)
            seen[c].append(x[:4] if x and None not in x[:4] else None)
    out = {}
    for c, h in seen.items():
        pairs = list(zip(h[-GAPS - 1:-1], h[-GAPS:]))
        gaps = [b[0] / a[3] - 1 for a, b in pairs if a and b]
        last = [b for b in h[-RANGE:] if b]
        if len(gaps) < GAPS - 10 or len(last) < RANGE:
            continue
        ups = [g for g in gaps if g > 0]
        out[c] = dict(rate=len(ups) / len(gaps), median_gap=median(ups) if ups else None,
                      range=fmean((b[1] - b[2]) / b[3] for b in last))
    return out


def tick_ceil(price):
    from .watch_page import TICKS

    step = next((s for limit, s in TICKS if price <= limit), 500)
    return ceil(round(price / step, 6)) * step


def earnings_soon(row, today):
    when = row.get("next_earnings")
    if isinstance(when, dict):
        when = when.get("estimated_date")
    try:
        when = date.fromisoformat(str(when)[:10]) if when else None
    except ValueError:
        return None
    return when if when and today <= when <= today + EARNINGS_SOON else None


def sort_out(rows, quotes, past, market_move, today, disclosed=()):
    """(picks, others): picks as (row, quote, past, move), best share first; others as (row, reason)."""
    ranges = [past[r["code"]]["range"] for r in rows if r["code"] in past]
    cut = median(ranges) if ranges else None
    picks, others = [], []
    for r in rows:
        q, p = quotes.get(r["code"]), past.get(r["code"])
        move = q["price"] / q["previous"] - 1 if q and q.get("previous") else None
        reason = None
        if r.get("status") == "held":
            reason = "保有中"
        elif r.get("long"):
            reason = "数か月持つ銘柄（本体の表で買う）"
        elif r["code"][:4] in disclosed:
            reason = "今日の開示あり"
        elif r.get("cancel") or r.get("waiting") or r.get("earnings_in_plan") or not r.get("candidate"):
            reason = f"夜のページで候補外（{r.get('verdict') or '—'}）"
        elif earnings_soon(r, today):
            reason = f"決算 {earnings_soon(r, today):%m/%d}"
        elif p is None or p["median_gap"] is None:
            reason = "過去の値段が足りない"
        elif move is None:
            reason = "今日の値段を読めず"
        elif cut is not None and p["range"] > cut:
            reason = f"値動きが大きい（1日の値幅 {100 * p['range']:.1f}%）"
        elif move > FALL[1]:
            reason = f"今日は上げ（{pct(move)}）"
        elif move < FALL[0]:
            reason = f"下げすぎ（{pct(move)}）"
        if market_move is not None and market_move <= MARKET_FLOOR and reason is None:
            reason = "相場が −1%以下の日"
        if reason:
            others.append((r, reason))
        else:
            picks.append((r, q, p, move))
    picks.sort(key=lambda x: (-x[2]["rate"], x[3]))
    return picks, others


def tick_floor(price):
    from .watch_page import tick_floor as floor_

    return floor_(price)


def page(limits_day, rows, quotes, market, past, now, disclosed=(), today=None):
    today = today or now.date()
    times = [q["at"] for q in quotes.values() if q]
    at = max(times).strftime("%H:%M") if times else None
    market_move = market["price"] / market["previous"] - 1 if market and market.get("previous") else None
    out = [f"{now:%H:%M} の確認。値段は Yahoo の" + (f" {at} 時点" if at else "") + "（約20分遅れ）。引けまでに入れ替わる。"
           f"選び方は利用者の買い方（{limits_day:%m/%d} の夜のページの候補から、値動きが穏やかで今日 0〜−2% の銘柄を、"
           "相場が −1%より上の日に引けで買う）。", ""]
    out.append("相場（TOPIX連動ETF 1306）：前日比 " + (pct(market_move) if market_move is not None else "—")
               + ("。**−1%以下なので、今日は選ばない。**" if market_move is not None and market_move <= MARKET_FLOOR else "。"))
    out.append("")
    if not times:
        out += ["今日の値段はまだありません（9:00 の寄り付きの前、または Yahoo から読めなかった）。", ""]
    picks, others = sort_out(rows, quotes, past, market_move, today, disclosed)
    out += ["## 引けで買うなら", ""]
    if picks:
        out += ["| 銘柄 | 今の値段<br>前日比 | 過去60日<br>寄りが上 | 売り（寄りの上げ幅の中央値） | 損切り −3% | 100株 |",
                "| --- | ---: | ---: | --- | ---: | ---: |"]
        for r, q, p, move in picks:
            price = q["price"]
            over = "<br>**上限超え**" if r.get("max_yen") and price * 100 > r["max_yen"] else ""
            out.append(f"| {r['name']} | {yen(price)}<br>{pct(move)} | {100 * p['rate']:.0f}% | "
                       f"+{100 * p['median_gap']:.1f}%：{yen(tick_ceil(price * (1 + p['median_gap'])))}円 | "
                       f"{yen(tick_floor(price * (1 + STOP)))}円 | {yen(price * 100)}円{over} |")
        out.append("")
    else:
        out += ["当たる銘柄はありません。買わないのも判断です。", ""]
    out += ["## 当たらない銘柄", "", "| 銘柄 | 理由 |", "| --- | --- |"]
    out += [f"| {r['name']} | {reason} |" for r, reason in others]
    out += ["",
            "- 売りと損切りの値段は今の値段からの目安。買ったら、約定した値段から指値（+中央値）と逆指値（−3%）を置き直す。"
            "指値は届くまで置いたまま（検証では最長20営業日）。",
            "- 並びは過去60日に寄りが前日の引けより上だった割合の順。ただし、この割合は明日の寄りをほとんど当てない"
            "（既に見たデータ 2017-12〜2026-11 の集計では、割合の高い3分の1でも寄りが上は51〜52%、全体で約50%）。",
            "- 過去に売値によく届いた銘柄だけを買う形も、損切りまで含めた平均は良くならなかった"
            "（2022〜2024-12 で −0.09%。docs/analysis/close-small-target/result-v3.md）。",
            "- 寄りで売値に届くのは約4回に1回。この買い方の平均は既に見たデータでほぼ0（2017-12〜2024-12）で、"
            "全部の候補を買う形より大きな負けは減った（最大 −9.6%）。利益を約束するものではありません。",
            "- 同時に持つのは1銘柄の上限（100株・50万円）と現金20%の範囲で。"]
    return "\n".join(out) + "\n"


def make(today, now, out_dir, fetch=yahoo_get, swing_root="data/swing", reports_dir="data/holdings/reports"):
    """Write ``<out_dir>/<today>-close.md``; returns (path, count of prices read) or (None, 0) without a page."""
    from .live_prices import disclosed_today

    source = limits_file(out_dir, today)
    if source is None:
        return None, 0
    saved = json.loads(source.read_text(encoding="utf-8"))
    rows = saved["rows"]
    quotes = {}
    for code in [r["code"] for r in rows] + [MARKET]:
        try:
            quotes[code] = quote(fetch, code, today)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            quotes[code] = None
    market = quotes.pop(MARKET, None)
    try:
        past = history(swing_root, [r["code"] for r in rows], today)
    except (OSError, ValueError, KeyError):
        past = {}
    target = Path(out_dir) / f"{today}-close.md"
    publish(target, page(datetime.fromisoformat(saved["day"]).date(), rows, quotes, market, past, now,
                         disclosed_today(reports_dir, today), today))
    return target, sum(1 for q in quotes.values() if q)
