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

from .market_view import last_us_session, short, us_line, web_sources

DROP_PCT = -2.0
VIX_HIGH = 30.0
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


def lines(market, preopen, order, sector_of, label, measured=None):
    """The page's market section; ``order`` are the page rows in table order, ``sector_of`` maps a code to its
    sector and ``label`` a row to its name with code."""
    out = ["## 予定と米国の流れ（参考）", ""]
    events = (market or {}).get("events")
    if events:
        for e in events:
            out.append(f"- **{e['name']}**（{e['date'][5:].replace('-', '/')}）：{WHEN.get(e['kind'], '')}")
    elif events is not None:
        out.append("- 今後5営業日に、市場全体の大きな予定はない")
    us = (market or {}).get("us")
    if us:
        out.append(f"- 引けの時点で分かっていた米国：{us_text(us)}")
    if preopen is None:
        out.append("- 前夜の米国：確認待ち（取引日の朝7時に確認を開始）。**注文はこれを見てから置く**")
    else:
        us = preopen.get("us", {})
        checked = preopen["checked_at"]
        expected = preopen.get("expected_us_session") or str(last_us_session(date.fromisoformat(checked[:10])))
        current = {k: v for k, v in us.items() if v["date"] == expected}
        drop = big_drop(current)
        out.append(f"- 前夜の米国（{checked[11:16]} 時点）：{us_text(us, expected) or '取得できない'}")
        if (sources := web_sources(us)):
            out.append(f"  - ウェブで確認した値の出典　{sources}")
        if (unconfirmed := preopen.get("stale", []) + preopen.get("unavailable", [])):
            out.append(f"  - {'・'.join(unconfirmed)} は {expected[5:]} の値がまだない"
                       "（米国が休場なら問題ない）")
        if drop:
            out.append("  - **大きく下げた**（" + "、".join(drop) + "）：寄付きが安く始まりやすい（下の表）。過去の検証（mini-swing-v5）では、"
                       "その朝に買った取引が他の朝より悪かったことはなく、見送る根拠はない。損切りの逆指値は必ず置く")
        elif {"SP500", "NASDAQCOM", "VIXCLS"} <= current.keys():
            out.append("  - 大きな下げはない（S&P500・ナスダック −2% 以下、VIX 30 以上のどれにも当たらない）")
        else:
            out.append("  - 大きな下げの判定は未確認（対象日の指標が不足）")
    if measured:
        out += sensitivity(measured, order, sector_of, label)
    out.append("")
    return out


def sensitivity(measured, order, sector_of, label):
    """The table of how each watched stock's sector followed last night's S&P 500, most sensitive first."""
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
    out = ["", f"### 前夜の米国にどれだけつられやすいか（{measured['first'][:4]}〜{measured['last'][:4]}年の実績）", "",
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
