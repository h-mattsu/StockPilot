"""The market part of the watchlist page: the coming events (BOJ, FOMC, CPI, US jobs), the US session known at the
evening check and, once the morning check has run, last night's US session, and
how strongly each watched stock's TSE 33-sector followed last night's S&P 500 in 2017-2026 (``us_overnight``,
measured on seen data and saved in docs/analysis/us-overnight/sectors.json).

Everything here is reference, as in ``market_view``: no buy or sell condition uses it. The "big drop" mark (S&P 500
or NASDAQ down 2% or more, or VIX at 30 or above) reuses the thresholds fixed for overnight_guard, which never fired
in its test (docs/analysis/overnight-guard), and mini-swing-v5 found no reason to skip buying after
an S&P 500 night of -2% or worse (those mornings' trades were not worse than the others).
"""

from datetime import date
import gzip
import json
from pathlib import Path

from .market_view import US_ORDER, last_us_session, short
from .market_web import LABELS

DROP_PCT = -2.0
VIX_HIGH = 30.0
CRASH_PCT = -3.0  # the S&P 500 night after which the page shows deep limits (the user, 2026-12-20)
SURGE_PCT = 3.0  # the S&P 500 night after which the page warns against chasing the open (the user, 2026-12-20)
RESPONSE = Path(__file__).resolve().parent.parent / "docs/analysis/us-overnight/sectors.json"
ETF = "9999"
WHEN = dict(boj="結果は昼ごろ（時刻は決まっていない。取引時間中に出ることが多い）、総裁の会見は15:30から（引けと同じ時刻）。"
                "昼に残っている買いの指値は、発表直後の値動きでまとめて約定することがある",
            fomc="結果は日本時間の早朝（4時ごろ、夏は3時ごろ）。東京では当日の寄付きに出る",
            jp_cpi="8:30 発表（寄付きの前）",
            us_cpi="日本時間22:30（夏は21:30）。東京では翌朝の寄付きに出る",
            us_jobs="日本時間22:30（夏は21:30）。東京では次の寄付きに出る")


def sectors(supply_root, day):
    """``{code: TSE 33-sector code}`` from the newest monthly master saved on or before ``day``'s month."""
    folder = Path(supply_root) / "sector33"
    files = sorted(p for p in folder.glob("*.json.gz") if p.name[:7] <= f"{day:%Y-%m}") if folder.exists() else []
    if not files:
        return {}
    with gzip.open(files[-1], "rt", encoding="utf-8") as src:
        return json.load(src)


def response(path=RESPONSE):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def next_preopen(reports_dir, day):
    """The morning check of the session right after ``day`` (its previous session is ``day``), or None before it
    runs; a later morning's check is never used for an older page."""
    for path in sorted(Path(reports_dir).glob("????-??-??-preopen.json")):
        if path.name[:10] > str(day):
            found = json.loads(path.read_text(encoding="utf-8"))
            return found if found.get("previous_session") == str(day) else None
    return None


def big_drop(us):
    falls = [f"{short(us[k]['label'])} {us[k]['change_1_obs_pct']:+.2f}%" for k in ("SP500", "NASDAQCOM")
             if k in us and us[k]["change_1_obs_pct"] <= DROP_PCT]
    if "VIXCLS" in us and us["VIXCLS"]["value"] >= VIX_HIGH:
        falls.append(f"VIX {us['VIXCLS']['value']:.1f}")
    return falls


def last_night(preopen, target=None):
    """Last night's S&P 500 change; None when it is missing or the value is not last night's."""
    row = (preopen or {}).get("us", {}).get("SP500")
    if row is None or row["change_1_obs_pct"] is None:
        return None
    expected = preopen.get("expected_us_session") or str(last_us_session(target or date.fromisoformat(preopen["checked_at"][:10])))
    return row["change_1_obs_pct"] if row["date"] == expected else None


def crash(preopen, target=None):
    """Last night's S&P 500 change when it was ``CRASH_PCT`` or worse, else None."""
    change = last_night(preopen, target)
    return change if change is not None and change <= CRASH_PCT else None


def surge(preopen, target=None):
    """Last night's S&P 500 change when it was ``SURGE_PCT`` or better, else None."""
    change = last_night(preopen, target)
    return change if change is not None and change >= SURGE_PCT else None


def us_text(us, expected=None):
    """Each value with its US date; one older than the newest is marked old (its source had not updated)."""
    newest = expected or max((v["date"] for v in us.values()), default="")
    parts = []
    for key, row in us.items():
        if row.get("observed_at"):
            parts.append(us_line({key: row}))
            continue
        name = short(row["label"]).replace("（概算）", "")
        date_label = row["date"][5:].replace("-", "/")
        if row["date"] < newest:
            date_label += "・古い値"
        change = f"{row['change_1_obs_pct']:+.2f}%"
        if key == "VIXCLS":
            parts.append(f"{name} {row['value']:.1f}（前日比 {change}、{date_label}）")
        else:
            parts.append(f"{name} {change}（{date_label}）")
    return "、".join(parts)


def us_row(key, row, expected, checked):
    name = LABELS[key]
    if row is None or (expected and row["date"] > expected):
        state = "未確認" if checked else "確認待ち"
        return f"| {name} | — | — | {state} |"

    value = f"{row['value']:,.2f}"
    change = row["change_1_obs_pct"]
    change = f"{change:+.2f}%" if change is not None else "—"
    state = "確認済み" if row["date"] == expected else f"旧値（{row['date'][5:].replace('-', '/')}）"
    if row.get("observed_at"):
        observed = row["observed_at"][5:16].replace("-", "/").replace("T", " ")
        state += f"・参考値 {observed} JST"
    if "（概算）" in row["label"]:
        state += "・概算"
    if (source := row.get("source")):
        url = row.get("source_url")
        state += f"・[{source}](<{url}>)" if url else f"・{source}"
    return f"| {name} | {value} | {change} | {state} |"


def overnight(fetch, target, now):
    """The US session before ``target`` read when the evening page is made again after that session closed
    (a weekend or late rebuild), or None before the close or when nothing could be read. Reference only: the
    morning check still runs and its values replace these; the deep limits and the surge note wait for it."""
    from datetime import datetime

    from . import overseas
    from .market_view import US_CLOSE, us_markets

    expected = last_us_session(target)
    if datetime.combine(expected, US_CLOSE, overseas.NEW_YORK) > now:
        return None
    try:
        us, _ = us_markets(fetch, target, now)
    except (OSError, ValueError, KeyError):
        return None
    return dict(checked_at=now.isoformat(), expected_us_session=str(expected), us=us) if us else None


def lines(market, preopen, target=None, early=None):
    """Render the same market and events blocks for the evening and morning editions.

    ``early`` (from ``overnight``) fills the table of an evening page made after the US session closed."""
    market = market or {}
    if preopen is None and early is not None:
        us = early["us"]
        expected = early["expected_us_session"]
        current = {k: us[k] for k in US_ORDER if k in us and us[k]["date"] == expected}
        status = (f"{early['checked_at'][5:16].replace('-', '/').replace('T', ' ')} JST時点・"
                  f"{len(current)}/{len(US_ORDER)}指標（夕方版の作り直し時。朝7:00の確認で取り直す）")
        if (drop := big_drop(current)):
            move = "基準に該当（" + "、".join(drop) + "）"
        elif {"SP500", "NASDAQCOM", "VIXCLS"} <= current.keys():
            move = "基準に該当なし"
        else:
            move = "未確認（対象日の指標が不足）"
        sp = current.get("SP500", {}).get("change_1_obs_pct")
        if sp is not None and sp <= CRASH_PCT:
            move += "。S&P 500が−3%以下のため、朝7:00の確認後の朝版に「米国急落の朝の指値」を出す"
        elif sp is not None and sp >= SURGE_PCT:
            move += "。S&P 500が+3%以上のため、朝7:00の確認後の朝版に「米国急騰の朝の注意」を出す"
    elif preopen is None:
        us = {}
        expected = str(last_us_session(target)) if target else None
        status = "確認待ち（取引日の朝7:00 JSTに確認開始）"
        move = "朝の確認待ち"
    else:
        us = preopen.get("us", {})
        checked = preopen["checked_at"]
        expected = preopen.get("expected_us_session") or str(last_us_session(date.fromisoformat(checked[:10])))
        current = {k: us[k] for k in US_ORDER if k in us and us[k]["date"] == expected}
        status = f"{checked[11:16]} JST時点・{len(current)}/{len(US_ORDER)}指標を確認"
        if (drop := big_drop(current)):
            move = "基準に該当（" + "、".join(drop) + "）"
        elif {"SP500", "NASDAQCOM", "VIXCLS"} <= current.keys():
            move = "基準に該当なし"
        else:
            move = "未確認（対象日の指標が不足）"
    out = [
        "## 前夜の米国市場", "",
        f"- **米国現地の対象日** {expected or '—'}",
        f"- **確認状況** {status}",
        f"- **急変の目安** {move}",
        "",
        "| 指標 | 終値・参考値 | 前日比 | 確認状況・出典 |",
        "| --- | ---: | ---: | --- |",
    ]
    out.extend(us_row(key, us.get(key), expected, preopen is not None) for key in US_ORDER)
    out += ["", "急変の目安はS&P 500かNASDAQ総合が−2%以下、またはVIXが30以上。寄付き前の確認に使う参考情報です。"]
    if (evening_us := market.get("us")):
        out += ["", f"東京引け時点で分かっていた米国（参考）　{us_text(evening_us)}"]

    out += ["", "## 主な予定", ""]
    events = market.get("events")
    if events:
        for event in events:
            day = event["date"][5:].replace("-", "/")
            when = WHEN.get(event["kind"])
            out.append(f"- **{event['name']}（{day}）**" + (f"　{when}" if when else ""))
    elif events is not None:
        out.append("今後5営業日に、市場全体の大きな予定はありません。")
    else:
        out.append("今後の予定は未確認です。")
    return out + [""]


def sensitivity(measured, order, sector_of, label):
    """The table of how each watched stock's sector followed last night's S&P 500, most sensitive first."""
    out = ["## 米国市場と業種の関係（過去実績）", ""]
    if not measured:
        return out + ["集計データは未取得です。"]
    sectors, market = measured["sectors"], measured["market"]
    drop = market.get(f"≤{int(measured['big_drop_pct'])}%")
    groups = {}
    for n, r in enumerate(order, 1):
        code = sector_of(r["code"])
        key = code if code in sectors else ETF if code == ETF else None
        groups.setdefault(key, []).append(f"{n}.{label(r)}")
    rows = []
    for key, names in groups.items():
        if key == ETF:
            per = sum(v["gap_per_pct"] for v in sectors.values()) / len(sectors)
            after = drop and (drop["gap_pct"], drop["intraday_pct"])
            rows.append((per, "相場全体（33業種の平均）", after, names))
        elif key is None:
            rows.append((-1, "業種が分からない", None, names))
        else:
            v = sectors[key]
            after = v["after_drop"] and (v["after_drop"]["gap_pct"], v["after_drop"]["intraday_pct"])
            rows.append((v["gap_per_pct"], v["name"], after, names))
    out += [f"集計期間 {measured['first'][:4]}〜{measured['last'][:4]}年", "",
           "| 業種 | 前夜の S&P500 が1%動いたときの寄付き | S&P500 −2%以下の翌日（寄付き／日中） | 銘柄（一覧の順） |",
           "| --- | --- | --- | --- |"]
    for per, name, after, names in sorted(rows, key=lambda x: -x[0]):
        text = "—" if after is None else f"{after[0]:+.1f}%／{after[1]:+.1f}%"
        out.append(f"| {name} | {'—' if per < 0 else f'{per:.2f}%'} | {text} | {'・'.join(names)} |")
    if drop:
        out += ["", f"全体では、前夜の S&P500 が −2% 以下の翌日（{drop['days']}日）は寄付きが平均 {drop['gap_pct']:+.2f}% で始まり、"
                f"始値から引けは平均 {drop['intraday_pct']:+.2f}%（日中に上がった日 {drop['intraday_up_pct']}%）。"
                "売買の多い普通株を業種ごとに単純平均した、既に見たデータの集計で、検証ではない。"]
    return out
