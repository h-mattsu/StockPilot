"""The watched stocks' price now against the limit on the page (the user, 2026-12-23), a tab of the watchlist doc.

About every 15 minutes in the session (``daily_record.py --intraday-page``) the price of each stock of the newest
evening page before today (``<day>-limits.json``, written by ``watch_page.make``) is read from Yahoo's chart (about
20 minutes late) and set beside its limit, with the day's fall so far (from the open and from the high, beside the
market's: the TOPIX ETF 1306) and the terms the evening page set for a purchase ("if you buy": the highest price, the
stop and the take-profit). It is never a signal to buy: no tested rule says when a dip is worth buying (the afternoon
test of 2026-12-23 kept no shape), so a dip is only described, with the warnings found on data already seen.
"""

from datetime import date, datetime, timedelta
import json
from pathlib import Path
from urllib.request import Request, urlopen

from .files import publish
from .market import JAPAN

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}.T?interval=5m&range=1d"
MARKET = "13060"  # the TOPIX ETF, read for the market's move of the day
NEAR = 0.01  # "close to the limit": within 1% above it
DIP = -0.015  # a fall of the day worth telling: 1.5% under the open
ALONE = -0.01  # a fall "of the stock alone": at least 1 point worse than the market's since the open
GAP_UP = 0.03  # opened this much over the last close: not chased (downday study, seen data)
RECENT_DISCLOSURE = timedelta(days=14)


def yahoo_get(url):
    return urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read()


def quote(fetch, code, today):
    """Today's price, its time, the day's open, low and high; None when Yahoo has nothing of today yet."""
    result = json.loads(fetch(YAHOO.format(code[:4])))["chart"]["result"][0]
    meta = result["meta"]
    at = meta.get("regularMarketTime")
    if not at or meta.get("regularMarketPrice") is None:
        return None
    at = datetime.fromtimestamp(at, JAPAN.timezone)
    if at.date() != today:
        return None
    opens = [o for o in (result.get("indicators", {}).get("quote") or [{}])[0].get("open") or [] if o is not None]
    return dict(price=float(meta["regularMarketPrice"]), at=at, low=meta.get("regularMarketDayLow"),
                high=meta.get("regularMarketDayHigh"), open=opens[0] if opens else None,
                previous=meta.get("chartPreviousClose") or meta.get("previousClose"))


def limits_file(out_dir, today):
    """The newest ``<day>-limits.json`` of a day before ``today`` (the page the day's orders were placed from)."""
    found = sorted(p for p in Path(out_dir).glob("????-??-??-limits.json") if p.name[:10] < str(today))
    return found[-1] if found else None


def yen(v):
    return "—" if v is None else f"{v:,.1f}".rstrip("0").rstrip(".")


def pct(v):
    return f"{100 * v:+.1f}%"


def moves(q):
    """From the open and from the day's high, and the open over the last close; None where a value is missing."""
    p = q["price"]
    return dict(from_open=p / q["open"] - 1 if q.get("open") else None,
                from_high=p / q["high"] - 1 if q.get("high") else None,
                gap=q["open"] / q["previous"] - 1 if q.get("open") and q.get("previous") else None)


def shown_limit(row):
    """The limit the page buys at: the deep one for a stock that moves widely (sold the same day)."""
    return row.get("deep") if row.get("wide") else row.get("limit")


def state(row, q):
    """What the price says about the limit, in words."""
    limit = shown_limit(row)
    if row.get("status") == "held":
        return "保有中（買ったときの売りの注文のまま）"
    if limit is None:
        return "指値なし"
    if q["low"] is not None and q["low"] <= limit:
        return f"**届いた**（今日の安値 {yen(q['low'])}）"
    away = q["price"] / limit - 1
    if away <= NEAR:
        return f"あと {pct(away)[1:]}（指値の近く）"
    return "まだ上"


def if_buying(row):
    """The terms of the evening page for a purchase today, or why the page does not buy it."""
    if row.get("status") == "held":
        return "—（保有中）"
    if row.get("cancel") or row.get("waiting") or row.get("earnings_in_plan") or row.get("close") is None:
        return f"買わない（{row.get('verdict') or '値段なし'}）"
    if row.get("wide"):
        if not row.get("deep"):
            return "買わない（値動きが大きく、深い指値が置けない）"
        return (f"深い指値 {yen(row['deep'])}円以下・当日の引けで売る・逆指値 {yen(row.get('deep_stop'))}円"
                + lot(row, row["deep"]))
    if not row.get("candidate"):
        return f"候補外（{row.get('verdict')}）"
    parts = [f"{yen(row['limit'])}円以下", f"逆指値 {yen(row.get('stop'))}円"]
    if row.get("target"):
        parts.append(f"利確 {yen(row['target'])}円")
    return "・".join(parts) + lot(row, row["limit"])


def lot(row, price):
    yen_100 = price * 100
    over = "・**上限超え**" if row.get("max_yen") and yen_100 > row["max_yen"] else ""
    return f"・100株 {yen(yen_100)}円{over}"


def warnings(row, q, market, disclosed, today, recent=None):
    recent = recent or {}
    """Words of caution for the row: the day's fall and whether the market fell with it, a high open, a disclosure."""
    out = []
    if row["code"][:4] in disclosed:
        out.append("**今日の開示あり：先に読む**")
    m = moves(q)
    if m["gap"] is not None and m["gap"] >= GAP_UP:
        out.append(f"寄り {pct(m['gap'])}：追わない")
    if m["from_open"] is not None and m["from_open"] <= DIP:
        mm = moves(market)["from_open"] if market else None
        if mm is None:
            out.append(f"寄りから {pct(m['from_open'])}（相場は不明）")
        elif m["from_open"] - mm <= ALONE:
            out.append(f"寄りから {pct(m['from_open'])}：この銘柄だけの下げ（相場 {pct(mm)}）")
        else:
            out.append(f"寄りから {pct(m['from_open'])}：相場と一緒の下げ（相場 {pct(mm)}）")
    if row.get("wide"):
        out.append("値幅大：−3%に触れやすい")
    if recent.get(row["code"]):
        out.append(f"{recent[row['code']]:%m/%d} に決算などを開示：半月以内は弱め")
    earnings = row.get("next_earnings")
    if isinstance(earnings, dict):
        earnings = earnings.get("estimated_date")
    if earnings:
        try:
            when = date.fromisoformat(str(earnings)[:10])
        except ValueError:
            when = None
        if when and today <= when <= today + timedelta(days=7):
            out.append(f"決算 {when:%m/%d}")
    return "<br>".join(out) or "—"


def recent_disclosures(supply_root, today, codes):
    """{code: date} of an earnings disclosure within ``RECENT_DISCLOSURE`` before today (``regime_today``)."""
    from .regime_today import latest_disclosures

    try:
        found = latest_disclosures(supply_root, today, span=RECENT_DISCLOSURE.days)
    except (OSError, ValueError, KeyError):
        return {}
    return {c: v["disc"] for c, v in found.items() if c in codes and v.get("disc")}


def disclosed_today(reports_dir, today):
    """4-digit codes with a disclosure of today that must be read (``morning_news``), from the day's check file."""
    try:
        saved = json.loads((Path(reports_dir) / f"{today}-disclosures.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {code[:4] for code, found in (saved.get("rows") or {}).items()
            if any(r.get("hold") and str(r.get("published_at", ""))[:10] == str(today) for r in found)}


def page(limits_day, rows, quotes, market, now, missing, disclosed=(), today=None, recent=None):
    """Markdown of the tab (no title: the doc keeps its own title and byline)."""
    today = today or now.date()
    times = [q["at"] for q in quotes.values() if q]
    at = max(times).strftime("%H:%M") if times else None
    out = [f"{now:%H:%M} の確認。値段は Yahoo の" + (f" {at} 時点" if at else "") + "（約20分遅れ）、指値・売値は "
           f"{limits_day:%m/%d} の夜のページの「目安」。**買う合図ではありません。** 指値より上では買わない。", ""]
    if market:
        m = moves(market)
        change = pct(market["price"] / market["previous"] - 1) if market.get("previous") else "—"
        out += [f"相場（TOPIX連動ETF 1306）：前日比 {change}、寄りから "
                f"{pct(m['from_open']) if m['from_open'] is not None else '—'}。", ""]
    if not times:
        out += ["今日の値段はまだありません（9:00 の寄り付きの前、または Yahoo から読めなかった）。", ""]
    out += ["| 銘柄 | 今の値段<br>前日比 | 寄りから<br>高値から | 指値（目安）<br>状態 | 買うなら | 注意 |",
            "| --- | ---: | ---: | --- | --- | --- |"]
    for row in rows:
        q = quotes.get(row["code"])
        if not q:
            out.append(f"| {row['name']} | — | — | {yen(shown_limit(row))}<br>値段を読めず | {if_buying(row)} | — |")
            continue
        change = pct(q["price"] / q["previous"] - 1) if q.get("previous") else "—"
        m = moves(q)
        fall = "<br>".join(pct(v) if v is not None else "—" for v in (m["from_open"], m["from_high"]))
        out.append(f"| {row['name']} | {yen(q['price'])}<br>{change} | {fall} | {yen(shown_limit(row))}<br>{state(row, q)} | "
                   f"{if_buying(row)} | {warnings(row, q, market, disclosed, today, recent)} |")
    out.append("")
    if missing:
        out += [f"読めなかった銘柄：{'、'.join(missing)}", ""]
    out += ["- 「届いた」は今日の安値が指値以下だったという意味で、約定したかは楽天の画面で確かめる。",
            "- 「買うなら」は夜のページの条件のまま。買ったら逆指値をすぐ置く。ここを見て指値を上げない。",
            "- 下げが一時的かは、この表からは分からない。既に見たデータでは、日本だけで下げた日は日中さらに下がりやすく、"
            "業績の良い銘柄の下げが早く戻るとは確認できなかった。日中の形で買ってよい形も見つかっていない（2026-12-23 の検証）。",
            "- 「この銘柄だけの下げ」は、開示やニュースが理由のことがある。開示の確認は約15分ごとに別に行っている。"]
    return "\n".join(out) + "\n"


def make(today, now, out_dir, fetch=yahoo_get, reports_dir="data/holdings/reports", supply_root="data/supply"):
    """Write ``<out_dir>/<today>-live.md``; returns (path, count of prices read) or (None, 0) without a page's limits."""
    source = limits_file(out_dir, today)
    if source is None:
        return None, 0
    saved = json.loads(source.read_text(encoding="utf-8"))
    rows = saved["rows"]
    quotes, missing = {}, []
    for code in [r["code"] for r in rows] + [MARKET]:
        if code in quotes:
            continue
        try:
            quotes[code] = quote(fetch, code, today)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            quotes[code] = None
            if code != MARKET:
                missing.append(next(r["name"] for r in rows if r["code"] == code))
    market = quotes.get(MARKET)
    shown = {r["code"]: quotes.get(r["code"]) for r in rows}
    limits_day = datetime.fromisoformat(saved["day"]).date()
    target = Path(out_dir) / f"{today}-live.md"
    publish(target, page(limits_day, rows, shown, market, now, missing, disclosed_today(reports_dir, today), today,
                         recent_disclosures(supply_root, today, {r["code"] for r in rows})))
    return target, sum(1 for q in shown.values() if q)
