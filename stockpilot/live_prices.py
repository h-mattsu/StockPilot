"""The watched stocks' price now against the limit on the page (the user, 2026-12-23), a tab of the watchlist doc.

About every 15 minutes in the session (``daily_record.py --intraday-page``) the price of each stock of the newest
evening page before today (``<day>-limits.json``, written by ``watch_page.make``) is read from Yahoo's chart (about
20 minutes late) and set beside its limit. It is never a signal to buy: it shows how far the price is from the limit,
so that a stock is not chased above it (8020 was bought above the page's limit on 2026-12-22).
"""

from datetime import datetime
import json
from pathlib import Path
from urllib.request import Request, urlopen

from .files import publish
from .market import JAPAN

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}.T?interval=5m&range=1d"
NEAR = 0.01  # "close to the limit": within 1% above it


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


def state(row, q):
    """What the price says about the limit, in words."""
    limit = row.get("limit")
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


def page(limits_day, rows, quotes, now, missing):
    """Markdown of the tab (no title: the doc keeps its own title and byline)."""
    times = [q["at"] for q in quotes.values() if q]
    at = max(times).strftime("%H:%M") if times else None
    out = [f"{now:%H:%M} の確認。値段は Yahoo の" + (f" {at} 時点" if at else "") + "（約20分遅れ）、指値は "
           f"{limits_day:%m/%d} の夜のページの「目安」。**買う合図ではありません。** 指値より上では買わない。", ""]
    if not times:
        out += ["今日の値段はまだありません（9:00 の寄り付きの前、または Yahoo から読めなかった）。", ""]
    out += ["| 銘柄 | 今の値段 | 前日比 | 指値（目安） | 今と指値 | 今日の安値 | 状態 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |"]
    for row in rows:
        q = quotes.get(row["code"])
        if not q:
            out.append(f"| {row['name']} | — | — | {yen(row.get('limit'))} | — | — | 値段を読めず |")
            continue
        change = pct(q["price"] / q["previous"] - 1) if q.get("previous") else "—"
        gap = pct(q["price"] / row["limit"] - 1) if row.get("limit") else "—"
        out.append(f"| {row['name']} | {yen(q['price'])} | {change} | {yen(row.get('limit'))} | {gap} | "
                   f"{yen(q['low'])} | {state(row, q)} |")
    out.append("")
    if missing:
        out += [f"読めなかった銘柄：{'、'.join(missing)}", ""]
    out += ["- 「届いた」は今日の安値が指値以下だったという意味で、約定したかは楽天の画面で確かめる。",
            "- 指値・売りの条件は夜のページのまま。ここを見て指値を上げない。"]
    return "\n".join(out) + "\n"


def make(today, now, out_dir, fetch=yahoo_get):
    """Write ``<out_dir>/<today>-live.md``; returns (path, count of prices read) or (None, 0) without a page's limits."""
    source = limits_file(out_dir, today)
    if source is None:
        return None, 0
    saved = json.loads(source.read_text(encoding="utf-8"))
    rows = saved["rows"]
    quotes, missing = {}, []
    for row in rows:
        try:
            quotes[row["code"]] = quote(fetch, row["code"], today)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            quotes[row["code"]] = None
            missing.append(row["name"])
    limits_day = datetime.fromisoformat(saved["day"]).date()
    target = Path(out_dir) / f"{today}-live.md"
    publish(target, page(limits_day, rows, quotes, now, missing))
    return target, sum(1 for q in quotes.values() if q)
