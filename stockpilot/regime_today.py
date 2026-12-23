"""The morning's market type (regime-map-v1) and what it means for the watched stocks, for a tab of the watchlist page.

The user asked on 2026-12-23 for a tab that says, before the open, which kind of morning it is and which watched
stocks the views of that kind point at. The kinds, their order and thresholds are those of
``docs/analysis/afternoon-entry/regime-map-v1.json`` (made from seen data 2016-2026; only views that held in both
halves were kept, and the map itself is judged only by the forward record). Nothing here is a validated rule.

Values: the US closes known before the open (Cboe: S&P 500, DJX for the Dow, VIX; Yahoo Finance: NASDAQ, SOX, the
10-year yield, dollar-yen). A value that cannot be read makes the kinds that need it undecidable: the first kind that
is decided is taken, marked provisional when an undecidable kind stands above it, and the views of an undecidable kind
are never used (the map's rule). The stock features are computed as in ``data/downday/build.py`` over the 1,000 most
traded general-market stocks up to the previous session, and a watched stock is marked when it is in the map's part
of that distribution (for example the top 20% by beta on the S&P 500).
"""

from bisect import bisect_left
from datetime import date, datetime, time, timedelta, timezone
import gzip
import json
from math import sqrt
from pathlib import Path
from statistics import fmean
from urllib.request import Request, urlopen

from .names import label
from .overseas import NEW_YORK
from .us_drop_ledger import beta, since_prev

MAP = Path(__file__).resolve().parent.parent / "docs/analysis/afternoon-entry/regime-map-v1.json"
UNIVERSE, TURNOVER_DAYS, BETA_DAYS = 1000, 20, 250
US_CLOSE = time(16, 15)
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=2y&interval=1d"
YAHOO_SYMBOLS = {"nasdaq": "%5EIXIC", "sox": "%5ESOX", "us10y": "%5ETNX", "usdjpy": "JPY%3DX"}
POINTS = ("vix", "us10y")  # changes in points, the rest in ratio
NAMES = {"spx": "S&P 500", "djia": "NYダウ", "nasdaq": "NASDAQ総合", "sox": "半導体指数（SOX）", "vix": "VIX",
         "us10y": "米10年金利", "usdjpy": "ドル円"}
GOOD = ("good_broad", "good_sox", "good_nasdaq", "good_yen", "good_vix")
RECENT_DISCLOSURE_DAYS = 19


def read_map(path=MAP):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def yahoo_get(url):
    return urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()


def yahoo_series(fetch, symbol, now, fx=False):
    """{date: close} of a Yahoo daily chart; for an index only the sessions closed at ``now`` (a live bar is dropped).
    Dollar-yen bars are dated by their UTC day (as in data/downday/build.py) and the live one is kept: at a Tokyo
    morning the bar of the day before is still running, and its last value is the rate known then."""
    result = json.loads(fetch(YAHOO.format(symbol)))["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    out = {}
    for stamp, value in zip(result["timestamp"], closes):
        if value is None:
            continue
        if fx:
            day = datetime.fromtimestamp(stamp, timezone.utc).date()
            if datetime.fromtimestamp(stamp, timezone.utc) > now:
                continue
        else:
            day = datetime.fromtimestamp(stamp, NEW_YORK).date()
            if datetime.combine(day, US_CLOSE, NEW_YORK) > now:
                continue
        out[day] = float(value)
    meta = result.get("meta", {})
    if not fx and meta.get("regularMarketPrice") and meta.get("regularMarketTime"):
        # the bar of the last session often has no close yet; the quote after the session holds it
        at = datetime.fromtimestamp(meta["regularMarketTime"], NEW_YORK)
        if at <= now and at.time() >= time(15, 0):
            out[at.date()] = float(meta["regularMarketPrice"])
    return out


def series(now, cboe_fetch, cboe_series, fetch=yahoo_get):
    """{key: {date: value}} and the problems met; a series that cannot be read is left out."""
    out, missing = {}, []
    for key, name, scale in (("spx", "SPX", 1), ("djia", "DJX", 100), ("vix", "VIX", 1)):
        try:
            out[key] = {d: v for d, v in cboe_series(cboe_fetch, name, scale).items()
                        if datetime.combine(d, US_CLOSE, NEW_YORK) <= now}
        except (OSError, ValueError, KeyError) as err:
            missing.append(f"{NAMES[key]}: {err}")
    for key, symbol in YAHOO_SYMBOLS.items():
        try:
            out[key] = yahoo_series(fetch, symbol, now, fx=key == "usdjpy")
        except (OSError, ValueError, KeyError, IndexError, TypeError) as err:
            missing.append(f"{NAMES[key]}: {err}")
    return out, missing


def changes(data, day, previous, expected):
    """{key: dict(date, value, change)} since the previous Tokyo session; a US index whose last close is older than
    ``expected`` (last night's US session) counts as missing, since its move would be a day late."""
    out = {}
    for key, values in data.items():
        move = since_prev(values, day, previous) if values else None
        if not move or (key != "usdjpy" and move["date"] < str(expected)):
            continue
        change = move["close"] - move["prev_close"] if key in POINTS else move["change"]
        out[key] = dict(date=move["date"], value=move["close"], change=change)
    return out


def test(condition, values):
    """True / False, or None when a value it needs is missing and the known ones do not already rule it out."""
    known = True
    for c in condition.get("all", []):
        key = c["col"].replace("_since_prev", "").replace("_minus_", "-")
        if "-" in key:
            a, b = key.split("-")
            v = values[a]["change"] - values[b]["change"] if a in values and b in values else None
        else:
            v = values[key]["change"] if key in values else None
        if v is None:
            known = None
            continue
        x, op = c["value"], c["op"]
        ok = {"<=": v <= x, ">=": v >= x, ">": v > x, "<": v < x, "abs<=": abs(v) <= x}[op]
        if not ok:
            return False
    return known


def classify(regimes, values):
    """(regime, provisional, undecided ids above it): the first kind decided to hold, in the map's order."""
    undecided = []
    for r in sorted(regimes, key=lambda r: r["order"]):
        result = test(r["condition"], values) if r["condition"].get("all") else True
        if result is None:
            undecided.append(r["id"])
        elif result:
            return r, bool(undecided), undecided
    return None, bool(undecided), undecided


def latest_disclosures(supply_root, day, span=400):
    """{code: dict(disc, eqar, op_margin, fop_growth, revision)} from the earnings disclosures before ``day``."""
    folder = Path(supply_root) / "fins_summary"
    first = day - timedelta(days=span)
    state = {}
    for path in sorted(folder.glob("*.json.gz")):
        when = date.fromisoformat(path.name[:10])
        if when < first or when >= day:
            continue
        with gzip.open(path, "rt", encoding="utf-8") as src:
            docs = json.load(src)
        for d in sorted(docs, key=lambda r: (r["DiscDate"], r.get("DiscTime") or "")):
            s = state.setdefault(d["Code"], dict(fy_op=None, forecast=None, target=None, revision=0, eqar=None,
                                                 op_margin=None, disc=None))
            num = lambda k: float(d[k]) if d.get(k) not in (None, "") else None
            fy = d.get("CurPerType") == "FY"
            if fy and num("OP") is not None:
                s["fy_op"] = num("OP")
                sales = num("Sales")
                s["op_margin"] = s["fy_op"] / sales if sales else None
            fc, target = (num("NxFOP"), d.get("NxtFYSt")) if fy else (num("FOP"), d.get("CurFYSt"))
            if fc is not None:
                if target == s["target"] and s["forecast"]:
                    s["revision"] = (fc > s["forecast"]) - (fc < s["forecast"])
                elif target != s["target"]:
                    s["revision"] = 0
                s["forecast"], s["target"] = fc, target
            if num("EqAR") is not None:
                s["eqar"] = num("EqAR")
            s["disc"] = date.fromisoformat(d["DiscDate"])
    for s in state.values():
        s["fop_growth"] = s["forecast"] / s["fy_op"] - 1 if s["forecast"] is not None and s["fy_op"] else None
    return state


def features(sessions, rows, masters, data, day):
    """Per stock of the 1,000 most traded: beta_spx, beta_usdjpy, vol20, range20, ret20, above SMA20, price."""
    last = sessions[-1]
    month = masters.get(f"{day:%Y-%m}") or masters.get(f"{last:%Y-%m}") or {}
    recent = sessions[-TURNOVER_DAYS:]
    turnover = {}
    for code in rows[last]:
        if code in month:
            values = [rows[s][code][5] for s in recent if code in rows[s] and rows[s][code][5] is not None]
            if len(values) >= TURNOVER_DAYS * 0.8:
                turnover[code] = fmean(values)
    universe = sorted(turnover, key=lambda c: -turnover[c])[:UNIVERSE]
    window = sessions[-BETA_DAYS - 1:]
    move = lambda key: [None] + [(since_prev(data.get(key, {}), s, p) or {}).get("change")
                                 for p, s in zip(window, window[1:])]
    spx, fx = move("spx"), move("usdjpy")
    out = {}
    for code in universe:
        bars = [rows[s].get(code) for s in window]
        gaps, ccs = [None], [None]
        for a, b in zip(bars, bars[1:]):
            gaps.append(b[0] / a[3] - 1 if a and b and a[3] and b[0] else None)
            ccs.append(b[3] / a[3] - 1 if a and b and a[3] and b[3] else None)
        last20 = [b for b in bars[-20:] if b and b[3]]
        cc20 = [x for x in ccs[-20:] if x is not None]
        closes = [b[3] for b in last20]
        out[code] = dict(
            beta_spx=beta(gaps, spx), beta_usdjpy=beta(ccs, fx),
            vol20=sqrt(fmean(x * x for x in cc20)) if len(cc20) >= 16 else None,
            range20=fmean((b[1] - b[2]) / b[3] for b in last20) if len(last20) >= 16 else None,
            ret20=bars[-1][3] / bars[-21][3] - 1 if bars[-1] and len(bars) > 21 and bars[-21] else None,
            above_sma20=bars[-1][3] > fmean(closes) if bars[-1] and len(closes) >= 16 else None)
    return out


def share_rank(values, value):
    """Share of ``values`` at or below ``value`` (0..1)."""
    ordered = sorted(v for v in values if v is not None)
    return bisect_left(ordered, value + 1e-15) / len(ordered) if ordered and value is not None else None


def marks(regime, feats, fins, watched, day):
    """{code: [mark, ...]} for the watched stocks: the map's views of the regime that a stock's numbers meet, and the
    common ones (large daily range; a disclosure in the last ~half month)."""
    ranks = {k: {c: share_rank([f[k] for f in feats.values()], f[k]) for c, f in feats.items()}
             for k in ("beta_spx", "beta_usdjpy", "vol20", "range20", "ret20")}
    eqars = [fins[c]["eqar"] for c in feats if c in fins and fins[c]["eqar"] is not None]
    out = {}
    rid = regime["id"] if regime else None
    for code in watched:
        f, r, m = feats.get(code), {k: v.get(code) for k, v in ranks.items()}, []
        g = fins.get(code, {})
        if f:
            if rid in ("us_broad_down", "vix_spike") and r["beta_spx"] is not None and r["beta_spx"] > 0.8:
                m.append("見る：米国に連動しやすい（上位20%）")
            if rid == "yen_strong":
                if r["beta_usdjpy"] is not None and r["beta_usdjpy"] > 0.8:
                    m.append("避ける：輸出寄り（円安で上げやすい上位20%）")
                if (r["beta_usdjpy"] is not None and r["beta_usdjpy"] <= 0.2 and g.get("eqar") is not None
                        and share_rank(eqars, g["eqar"]) > 0.5):
                    m.append("見る：内需寄りで自己資本比率が高い")
            if rid in GOOD:
                if r["ret20"] is not None and r["ret20"] > 0.8 and f["above_sma20"]:
                    m.append("寄りで買わない：勢いのある銘柄（20日の上げ上位20%）")
                if g.get("fop_growth") is not None and g.get("revision") == 1 and g["fop_growth"] > 0:
                    m.append("寄りで買わない：直近に業績予想を上げた")
            if rid == "calm":
                if r["vol20"] is not None and r["vol20"] <= 0.2:
                    m.append("見る：値動きが小さい（−1%の指値向き）")
                if r["vol20"] is not None and r["vol20"] > 0.8:
                    m.append("避ける：値動きが大きい（3日持たない）")
            if r["range20"] is not None and r["range20"] > 0.8:
                m.append("注意：1日の値幅が大きく −3%に触れやすい")
        if g.get("disc") and (day - g["disc"]).days <= RECENT_DISCLOSURE_DAYS:
            m.append(f"注意：{g['disc']:%m/%d} に決算などを開示（半月以内は届いた後も弱め）")
        if m:
            out[code] = m
    return out


def page(day, regime, provisional, undecided, values, missing, view_marks, names, regimes, made_at):
    by_id = {r["id"]: r for r in regimes}
    head = regime["name_ja"] if regime else "判定できない"
    lines = [f"{day:%Y-%m-%d} の寄り付き前の判定（前夜の米国などの値で決める。地図の版：regime-map-v1）。", "",
             f"## 今日は「{head}{'（暫定）' if provisional else ''}」", ""]
    if provisional:
        lines += ["値が欠けていて、上の順位の種類（" + "、".join(by_id[u]["name_ja"] for u in undecided)
                  + "）に当たるかが判定できません。その種類の見方は使いません。", ""]
    views = (regime or {}).get("watch", []) + (regime or {}).get("avoid", [])
    if regime and views:
        lines += ["**この日の見方**（過去の2つの期間でそろったものだけ。どれも前向きの記録で確かめる前の参考）", ""]
        for v in regime.get("watch", []):
            lines.append(f"- 見る：{v['action_ja']}")
        for v in regime.get("avoid", []):
            lines.append(f"- 避ける：{v['action_ja']}")
        lines.append("")
    else:
        lines += ["**特別な見方はありません。** いつもの監視リストどおりです。", ""]
    lines += ["## 監視リストの銘柄の印", ""]
    if view_marks:
        lines += ["| 銘柄 | 印 |", "| --- | --- |"]
        for code, m in view_marks.items():
            lines.append(f"| {label(names.get(code), code)} | {'<br>'.join(m)} |")
    else:
        lines.append("今日の見方と共通の注意に当たる銘柄はありません。")
    lines += ["", "## 判定に使った値（前の営業日から寄り付き前まで）", "", "| 指標 | 値 | 変化 | 日付 |",
              "| --- | ---: | ---: | --- |"]
    for key in ("spx", "djia", "nasdaq", "sox", "vix", "us10y", "usdjpy"):
        v = values.get(key)
        if v is None:
            lines.append(f"| {NAMES[key]} | 取得できず | — | — |")
            continue
        change = f"{v['change']:+.2f}pt" if key in POINTS else f"{100 * v['change']:+.2f}%"
        lines.append(f"| {NAMES[key]} | {v['value']:,.2f} | {change} | {v['date'][5:]} |")
    if missing:
        lines += ["", "取得できなかった値：" + "；".join(missing)]
    lines += ["", "## どの日にも共通する注意", "",
              "- −3%の損切りに触れるかは、ほぼ銘柄の値動きの大きさで決まる（1日の値幅が上位20%の銘柄は、普通の日でも約3割が当日に触れる）。",
              "- 前日の終値から +3%を超えて寄り付いた銘柄を、寄り付きで追わない（寄り→引けで平均 −0.5%、4割強が −3%に触れた）。",
              "- 決算などの開示から半月以内の銘柄は、指値に届いた後も少し弱い。", "",
              "種類の決め方と根拠：docs/analysis/afternoon-entry/regime-map-v1.json（過去10年の日足での探索。確かめた期間はすでに見ているので、効果は今後の記録で判断する）。"]
    return "\n".join(lines) + "\n"


def make(day, now, data_root, supply_root, watchlist_path, out_dir, cboe_fetch, cboe_series, fetch=yahoo_get):
    """Write ``<out_dir>/<day>-regime.md``; returns its path and the regime id."""
    from .swing_data import load
    from .watchlist import load as load_watchlist

    regimes = read_map()["regimes"]
    known = [date.fromisoformat(d) for d in json.loads((Path(data_root) / "sessions.json").read_text())]
    before = [d for d in known if d < day]
    if not before:
        raise ValueError("前の営業日の日足がありません")
    previous = before[-1]
    expected = day - timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= timedelta(days=1)
    data, missing = series(now, cboe_fetch, cboe_series, fetch)
    values = changes(data, day, previous, expected)
    for key in NAMES:
        if key in data and key not in values:
            missing.append(f"{NAMES[key]}: 前夜（{expected:%m/%d}）の終値がまだない")
    regime, provisional, undecided = classify(regimes, values)
    start = known[max(0, bisect_left(known, previous) - BETA_DAYS - 5)]
    sessions, bars, masters, _ = load(data_root, start, previous)
    rows = dict(bars())
    feats = features(sessions, rows, masters, data, day)
    fins = latest_disclosures(supply_root, day)
    _, entries = load_watchlist(watchlist_path)
    active = [e for e in entries if e.removed_on is None]
    names = {e.code: e.name for e in active}
    view_marks = marks(regime, feats, fins, [e.code for e in active], day)
    text = page(day, regime, provisional, undecided, values, missing, view_marks, names, regimes, now)
    out = Path(out_dir) / f"{day}-regime.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return out, (regime or {}).get("id"), provisional
