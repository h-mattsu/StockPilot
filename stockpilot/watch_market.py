"""The market part of the watchlist page: the coming events (BOJ, FOMC, CPI, US jobs), the US session known at the
evening check and, once the morning check has run, last night's US session, and which watched stocks tend to follow
what (from their TSE 33-sector).

Everything here is reference, as in ``market_view``: no buy or sell condition uses it. The "big drop" mark (S&P 500
or NASDAQ down 2% or more, or VIX at 30 or above) reuses the thresholds fixed for overnight_guard, which never fired
in its test (docs/analysis/overnight-guard), so pulling a limit on such a morning is the user's own choice, not a
measured rule. The sector-to-exposure table is a general reading of each sector's business, not a measured beta.
"""

from datetime import date
import gzip
import json
from pathlib import Path

from .market_view import short

DROP_PCT = -2.0
VIX_HIGH = 30.0
# TSE 33-sector code -> what it tends to follow overnight or on the BOJ (a general reading, not measured).
EXPOSURE = {
    "1050": "原油", "3300": "原油",
    "3500": "金・銅などの価格",
    "3600": "米国の景気・円高", "3650": "米国のハイテク・半導体株、円高", "3750": "米国のハイテク株、円高",
    "3700": "円高・米国の景気", "3350": "円高・米国の景気",
    "3250": "円高（海外の売上が大きい）",
    "3200": "円高・世界の景気", "3100": "円高・世界の景気", "3450": "円高・世界の景気", "5100": "世界の景気・円高",
    "6050": "資源価格・円高",
    "7050": "日銀の利上げ（上がると得をしやすい）", "7100": "日銀の利上げ・相場全体", "7150": "日銀の利上げ（上がると得をしやすい）",
    "7200": "日銀の利上げ（借入の費用が増える）", "8050": "日銀の利上げ（借入の費用が増える）",
    "9999": "相場全体",
}
DOMESTIC = "国内中心（全体が大きく下げた日の連れ安くらい）"
WHEN = dict(boj="結果は昼ごろ（時刻は決まっていない。取引時間中に出ることが多い）、総裁の会見は15:30から（引けの後）",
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


def exposure(sector):
    return EXPOSURE.get(sector, DOMESTIC) if sector else "業種が分からない"


def next_preopen(reports_dir, day):
    """The morning check of the first session after ``day``, or None before it runs."""
    later = sorted(p for p in Path(reports_dir).glob("????-??-??-preopen.json") if p.name[:10] > str(day))
    return json.loads(later[0].read_text(encoding="utf-8")) if later else None


def big_drop(us):
    falls = [f"{short(us[k]['label'])} {us[k]['change_1_obs_pct']:+.2f}%" for k in ("SP500", "NASDAQCOM")
             if k in us and us[k]["change_1_obs_pct"] <= DROP_PCT]
    if "VIXCLS" in us and us["VIXCLS"]["value"] >= VIX_HIGH:
        falls.append(f"VIX {us['VIXCLS']['value']:.1f}")
    return falls


def us_text(us):
    return "、".join(f"{short(v['label']).replace('（概算）', '')} {v['change_1_obs_pct']:+.2f}%"
                     + (f"（{v['value']:.1f}）" if k == "VIXCLS" else "") + f"（{v['date'][5:].replace('-', '/')}）"
                     for k, v in us.items())


def lines(market, preopen, order, sector_of, label):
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
        out.append("- 前夜の米国：まだ（寄付き前の6〜9時の自動実行でここに入る）。**注文はこれを見てから置く**")
    else:
        drop = big_drop(preopen.get("us", {}))
        out.append(f"- 前夜の米国（{preopen['checked_at'][11:16]} 時点）：{us_text(preopen.get('us', {})) or '取得できない'}")
        if preopen.get("stale"):
            out.append(f"  - {'・'.join(preopen['stale'])} は {preopen['expected_us_session'][5:]} の値がまだない"
                       "（米国が休場なら問題ない）")
        out.append("  - **大きく下げた**（" + "、".join(drop) + "）：下の「米国の影響を受けやすい」銘柄は、指値を外すか見送りを考える"
                   if drop else "  - 大きな下げはない（S&P500・ナスダック −2% 以下、VIX 30 以上のどれにも当たらない）")
    groups = {}
    for n, r in enumerate(order, 1):
        groups.setdefault(exposure(sector_of(r["code"])), []).append((n, r))
    out += ["", "| 何に左右されやすいか | 銘柄（一覧の順） |", "| --- | --- |"]
    for kind in sorted(groups, key=lambda k: (k == DOMESTIC, k == "相場全体", groups[k][0][0])):
        names = "・".join(f"{n}.{label(r)}" for n, r in groups[kind])
        out.append(f"| {kind} | {names} |")
    out += ["", "業種からの一般的な見方で、測ったものではない。米国の下げで指値を外す決まりも検証していない"
            "（前夜の S&P500・VIX で買いを取り消すルールは、検証期間に一度も発動せず評価できていない）。", ""]
    return out
