"""The market around a holdings check: events ahead, the TOPIX trend and the last US session.

Shown next to the holdings as reference only. None of it changes a sell condition or an alert: the rules built on
these inputs were either not adopted (TOPIX below its 200-session average, exit-rules-v1 G; the yen for car makers,
fx-review) or could not be judged (the overnight S&P 500 / VIX guard), see ``NOTE``.
"""

import csv
from datetime import date, datetime, time, timedelta
from io import StringIO

from . import market_calendar, overseas
from .market import JAPAN, MarketDataError
from .market_web import LABELS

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


# Cboe's own daily index files are updated the US evening after the close; FRED republishes the same closes a day
# or more later, too late for the Tokyo pre-open. DJX is the Dow Jones Industrial Average divided by 100.
CBOE_CSV = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv"
CBOE = {"SP500": ("SPX", "S&P 500", 1), "DOW": ("DJX", "NYダウ（概算）", 100), "VIXCLS": ("VIX", "VIX", 1)}
US_ORDER = ("SP500", "NASDAQCOM", "DOW", "VIXCLS", "DEXJPUS")
US_CLOSE = time(16, 15)


def cboe_series(fetch, name, scale):
    """{day: close} from a Cboe daily price file (the close is the last column)."""
    rows = list(csv.reader(StringIO(fetch(CBOE_CSV.format(name)).decode("utf-8-sig"))))
    if not rows or rows[0][0] != "DATE" or rows[0][-1] not in (name, "CLOSE"):
        raise ValueError(f"{name}: Cboe のCSV形式を確認できません")
    out = {}
    for row in rows[1:]:
        if not row or not row[-1]:
            continue
        month, day_, year = (int(x) for x in row[0].split("/"))
        value = float(row[-1]) * scale
        if value <= 0:
            raise ValueError(f"{name}: 不正な観測値")
        out[date(year, month, day_)] = value
    return out


def us_markets(fetch, day, now):
    """The latest S&P 500, NASDAQ, Dow, VIX and yen fixing that were known at ``now``.

    S&P 500, Dow and VIX come from Cboe (same evening); NASDAQ and the yen only from FRED, so they can be a day
    older. For S&P 500 and VIX the newer of the two is kept (Cboe on the same day); the Dow has no FRED series and
    is left out when Cboe cannot be read. Each row carries its own date and source."""
    rows, missing = {}, []
    for key, (name, label, scale) in CBOE.items():
        try:
            values = cboe_series(fetch, name, scale)
        except (OSError, ValueError, KeyError) as err:
            missing.append(f"Cboe {name}: {err}")
            continue
        known = sorted((d, v) for d, v in values.items()
                       if day - timedelta(days=21) <= d and datetime.combine(d, US_CLOSE, overseas.NEW_YORK) <= now)
        if len(known) >= 2:
            rows[key] = dict(label=label, date=str(known[-1][0]), value=round(known[-1][1], 2), source="Cboe",
                             change_1_obs_pct=round(100 * (known[-1][1] / known[-2][1] - 1), 2))
    try:
        items, gaps = overseas.context(overseas.dataset(fetch, day - timedelta(days=21), day), now)
    except (OSError, ValueError, KeyError) as err:
        if not rows:
            raise
        items, gaps = {}, [f"FRED: {err}"]
    for key, v in items.items():
        if key not in rows or rows[key]["date"] < str(v["date"]):   # the newer close wins; Cboe on a tie
            rows[key] = dict(label=v["label"], date=str(v["date"]), value=float(v["value"]), source="FRED",
                             change_1_obs_pct=float(v["change_1_obs_pct"]))
    missing += [g for g in gaps if g.split(":")[0] not in rows]
    return {k: rows[k] for k in US_ORDER if k in rows}, missing


def last_us_session(today):
    """The US weekday before the Tokyo date ``today`` (US holidays are not known here)."""
    day = today - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def short(label):
    return label.replace(" 終値", "").replace(" NY正午レート", "")


def us_line(us):
    parts = []
    for row in us.values():
        change = row["change_1_obs_pct"]
        when = row["date"][5:]
        if row.get("observed_at"):
            when = f"{row['observed_at'][5:16].replace('T', ' ')} JST参考値"
        compare = f"{change:+.2f}%、" if change is not None else ""
        parts.append(f"{short(row['label'])} {row['value']:,.2f}（{compare}{when}）")
    return "、".join(parts)


def web_sources(us):
    return "、".join(f"[{short(row['label'])}／{row['source']}](<{row['source_url']}>)"
                    for row in us.values() if row.get("source_url"))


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
        out.append("- 米国（直近の取引日）：" + us_line(us))
    out.append(f"- 注：{market['note']}")
    return out


PREOPEN_NOTE = ("前夜の米国は参考情報で、買う・売るの条件には使っていない。注文の条件は前日の終値で決まっている。"
                "前夜の S&P500・VIX で購入を取り消すルールは検証で発動0日のため評価できていない。1306 の過去（2017〜2026年、"
                "すでに見たデータ）では、前夜の S&P500 が −1% 以下の翌朝は寄付きが平均 −1.1% で始まり、その後20営業日の成績は"
                "平均より低くなかった")


def preopen(fetch, today, now, search=None):
    """Before the Tokyo open of ``today``: the US session that ended overnight, for the morning check.

    Reference only, like the rest of this module: it changes no buy or sell condition."""
    expected = last_us_session(today)
    try:
        us, missing = us_markets(fetch, today, now)
    except (OSError, ValueError, KeyError) as err:
        us, missing = {}, [f"米国市場: {err}"]
    needed = [k for k in US_ORDER if k not in us or us[k]["date"] < str(expected)]
    local = now.astimezone(JAPAN.timezone)
    if search is not None and needed and local.date() == today and local.time() < time(9) and (
        datetime.combine(expected, US_CLOSE, overseas.NEW_YORK) <= now
    ):
        quotes, gaps = search(expected, now, needed)
        us.update({k: quotes[k] for k in needed if k in quotes and quotes[k]["date"] == str(expected)})
        us = {k: us[k] for k in US_ORDER if k in us}
        missing += gaps
    stale = [short(v["label"]) for v in us.values() if date.fromisoformat(v["date"]) < expected]
    unavailable = [LABELS[k] for k in US_ORDER if k not in us]
    return dict(date=str(today), checked_at=now.isoformat(), us=us, expected_us_session=str(expected),
                stale=stale, unavailable=unavailable, missing=missing, note=PREOPEN_NOTE)


def preopen_lines(view, actions):
    """``actions`` is None when the previous session's check is missing: the orders are then undecided."""
    out = [f"# 寄付前の確認 {view['date']}（{view['checked_at'][11:16]}）", ""]
    if view["us"]:
        out.append("- 前夜の米国：" + us_line(view["us"]))
    if (sources := web_sources(view["us"])):
        out.append(f"- ウェブで確認した値の出典　{sources}")
    if (unconfirmed := view["stale"] + view.get("unavailable", [])):
        out.append(f"- 米国 {view['expected_us_session'][5:]} の値がまだない：{'・'.join(unconfirmed)}"
                   "（米国が休場なら問題ない）")
    out += [f"- 取得できない：{m}" for m in view["missing"]]
    out += ["", f"## 前営業日（{view['previous_session'][5:]}）の確認で対応が必要なこと"]
    if actions is None:
        out.append(f"- 前営業日（{view['previous_session']}）の確認がないため、寄付きの注文を判定できない。"
                   "古い確認の候補では注文しない（先に holdings check を実行する）")
    else:
        out += [f"- {a}" for a in actions] or ["- なし"]
    if view.get("held") is not None:
        out += ["", "## 保有株：今日すること"] + ([f"- {t}" for t in view["held"]] or ["- 保有中の個別株はない"])
    out += ["", "新しい買いの注文は、ここには出さない。監視リストのページの「今日の注文案」だけを見る。", "", f"注：{view['note']}"]
    return out


def preopen_summary(view, actions=()):
    """One line for the notification; every value carries its US date, so an old one shows as old."""
    day = lambda v: f"{int(v['date'][5:7])}/{int(v['date'][8:])}"
    parts = [f"{short(v['label']).replace('（概算）', '')} {v['change_1_obs_pct']:+.2f}%（{day(v)}）"
             for k, v in view["us"].items() if k in ("SP500", "NASDAQCOM", "DOW")]
    vix = view["us"].get("VIXCLS")
    if vix:
        parts.append(f"VIX {vix['value']:.1f}（{day(vix)}）")
    head = f"寄付前：米国 {'、'.join(parts)}" if parts else "寄付前：米国の値を取得できない"
    if (unconfirmed := view["stale"] + view.get("unavailable", [])):
        head += f"。{'・'.join(unconfirmed)} は {view['expected_us_session'][5:]} の値がまだない"
    if actions is None:
        head += "。前営業日の確認がなく、寄付きの注文は判定できない"
    return head
