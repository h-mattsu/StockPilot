"""The market around a holdings check: events ahead, the TOPIX trend and the last US session.

Shown next to the holdings as reference only. None of it changes a sell condition or an alert: the rules built on
these inputs were either not adopted (TOPIX below its 200-session average, exit-rules-v1 G; the yen for car makers,
fx-review) or could not be judged (the overnight S&P 500 / VIX guard), see ``NOTE``.
"""

from datetime import timedelta

from . import market_calendar, overseas
from .market import MarketDataError

EVENT_SESSIONS = 5
AVERAGES = (25, 200)
NOTE = ("市場の状況は参考情報で、売りの条件や通知には使っていない。これを使うルールは検証で採用されていない"
        "（TOPIX が200日平均以下なら買わない：不採用、ドル円で見立てを変える：不採用、前夜の S&P500・VIX で購入を"
        "取り消す：発動0日で評価不能）")


def events_ahead(source, day, events_path=None, horizon=EVENT_SESSIONS):
    """Market-wide events (BOJ, FOMC, CPI, payrolls, SQ) whose first reacting session is within ``horizon``."""
    data = market_calendar.load(events_path or market_calendar.DEFAULT_EVENTS)
    ahead = source.calendar(day, day + timedelta(days=30))
    sessions = sorted(d for d, trading in ahead.items() if trading)
    found = market_calendar.upcoming(day, sessions, data, horizon=horizon)
    rows = [dict(name=e["name"], kind=e["kind"], date=e["date"], first_session=e["first_session"],
                 sessions_until=e["sessions_until"]) for e in found["events"]]
    return rows, found["unchecked"]


def topix_trend(source, day):
    """The TOPIX close on ``day`` against its 25- and 200-session averages."""
    rows = source.records("/indices/bars/daily/topix", {"from": str(day - timedelta(days=420)), "to": str(day)})
    closes = [float(r["C"]) for r in sorted(rows, key=lambda r: r["Date"]) if r.get("C") is not None
              and r["Date"][:10] <= str(day)]
    if not closes:
        raise ValueError("TOPIX の終値がありません")
    out = dict(close=closes[-1], change_1d_pct=round(100 * (closes[-1] / closes[-2] - 1), 2) if len(closes) > 1 else None)
    for n in AVERAGES:
        if len(closes) >= n:
            average = sum(closes[-n:]) / n
            out[f"sma{n}"] = round(average, 2)
            out[f"gap_sma{n}_pct"] = round(100 * (closes[-1] / average - 1), 2)
    return out


def us_markets(fetch, day, now):
    """The latest S&P 500, NASDAQ, VIX and yen fixing that were known at ``now``."""
    items, missing = overseas.context(overseas.dataset(fetch, day - timedelta(days=21), day), now)
    rows = {k: dict(label=v["label"], date=str(v["date"]), value=float(v["value"]),
                    change_1_obs_pct=float(v["change_1_obs_pct"])) for k, v in items.items()}
    return rows, missing


def view(source, day, now, fetch, events_path=None):
    """The three parts above; a part that cannot be read is left out and named in ``missing``."""
    out, missing = dict(note=NOTE), []
    try:
        out["events"], unchecked = events_ahead(source, day, events_path)
        missing += [f"予定: {u}" for u in unchecked]
    except (MarketDataError, OSError, ValueError, KeyError) as err:
        missing.append(f"予定: {err}")
    try:
        out["topix"] = topix_trend(source, day)
    except (MarketDataError, OSError, ValueError, KeyError, TypeError) as err:
        missing.append(f"TOPIX: {err}")
    try:
        out["us"], gaps = us_markets(fetch, day, now)
        missing += [f"米国市場: {g}" for g in gaps]
    except (OSError, ValueError, KeyError) as err:
        missing.append(f"米国市場: {err}")
    return out, missing


def lines(market):
    """Markdown lines for the holdings report."""
    out = ["## 市場の状況（参考）"]
    events = market.get("events")
    if events is not None:
        if events:
            out.append("- 今後5営業日の予定：" + "、".join(
                f"{e['name']}（{e['first_session'][5:]}、{e['sessions_until']}営業日後に反映）" for e in events))
        else:
            out.append("- 今後5営業日に、市場全体の大きな予定はない")
    t = market.get("topix")
    if t:
        place = []
        for n in AVERAGES:
            if f"gap_sma{n}_pct" in t:
                gap = t[f"gap_sma{n}_pct"]
                place.append(f"{n}日平均より{'上' if gap > 0 else '下'}（{gap:+.2f}%）")
        day_move = f"（前日比 {t['change_1d_pct']:+.2f}%）" if t.get("change_1d_pct") is not None else ""
        out.append(f"- TOPIX {t['close']:,.2f}{day_move}" + (f"：{'、'.join(place)}" if place else ""))
    us = market.get("us")
    if us:
        out.append("- 米国（直近の取引日）：" + "、".join(
            f"{v['label'].replace(' 終値', '').replace(' NY正午レート', '')} {v['value']:,.2f}（{v['change_1_obs_pct']:+.2f}%、{v['date'][5:]}）"
            for v in us.values()))
    out.append(f"- 注：{market['note']}")
    return out
