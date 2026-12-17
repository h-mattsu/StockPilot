"""The watchlist as a page to read away from the desk: which stocks may be bought, in order, and at what limit.

Built after the evening holdings check (``data/holdings/reports/<day>.json``, its ``watchlist`` section) from the
daily bars cache (``data/swing``), and written as Markdown to ``data/watch/<day>.md``. The daily run copies it into
the user's Docs artifact (``publish``).

The order and the prices are arithmetic, not a validated method:

- Order: first the stocks whose own buy conditions were met on the close (not held, no results expected while held,
  no reason to stop watching), in the day's candidate screen order (its top 20, then its reserve; the others after
  them, by code); then those still waiting, the one closest to its condition first; then the rest. Until
  2026-12-17 the first group went furthest below its 20-day average first; mini-swing-v6 found that order worse
  than no order at all (2017-2026, every year of 2022-2026), and the user chose the screen order, itself not tested
  as an order.
- Limit prices: below the close by 0.5%, 1%, 2% and 3%, each with the share of the last 60 sessions in which the
  next day's low went below that depth (so a limit there would have filled). The suggested limit is the deepest one
  that filled on at least ``FILL_MIN`` of those days, never above the user's own "at or below" price. Buying lower
  on the day was not better on average in mini-swing-v1 (limit buys at -1%/-2% kept about the same mean); a lower
  limit buys cheaper when it fills and more often does not fill, which suits "no need to buy".
"""

from datetime import date, datetime, timedelta
from math import floor
from pathlib import Path
import json

DEPTHS = (0.005, 0.01, 0.02, 0.03)
LOOKBACK = 60
FILL_MIN = 0.4
TICKS = ((3000, 1), (5000, 5), (30000, 10), (50000, 50), (300000, 100))  # TSE standard; finer ones also accept these
NOTE = ("「買ってもいい」の並び順は、その日の候補スクリーニングの順位（上位20・控えの順、入っていない銘柄はその後）。"
        "以前の「20日平均から下に大きく離れている順」は、過去の検証（mini-swing-v6）で順番なしより悪かったためやめた。"
        "スクリーニングの順位も、並び順としては検証していない。指値は計算で出した目安で、"
        "過去の検証（mini-swing-v6）では、いつも −1% で置く場合と差を確認できなかった。安い指値ほど約定したときの値段は良いが、"
        "約定しない日が増える（買わない日があってよい）。過去の検証（mini-swing-v1）では、前日の終値より1〜2%下の指値で買っても、"
        "寄付きで買う場合と1回あたりの平均はほぼ同じだった。売りの条件は監視リストに決めた値（利益確定の指値・損切りの逆指値・期限）を、"
        "指値で買えた値段から計算したもの")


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


def plan_prices(price, plan):
    target = tick_floor(price * (1 + plan["target_pct"] / 100)) if plan.get("target_pct") is not None else None
    stop = tick_floor(price * (1 + plan["stop_pct"] / 100))
    return target, stop


def build(report, watch_entries, bars, screen_rank=None):
    """Rows in page order with their prices; ``watch_entries`` are the watchlist file's entries (for buy limits)."""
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
                   disclosures=r.get("disclosures", []), plan=r["plan"], size=r.get("size"), note=entry.get("note"),
                   cancel_terms=entry.get("cancel", {}), fill_days=days)
        if close is None:
            row["group"] = 3
            rows.append(row)
            continue
        ceiling = own_ceiling(entry, r)
        levels = []
        for d in DEPTHS:
            price = tick_floor(close * (1 - d))
            levels.append(dict(depth_pct=100 * d, price=price, fill_pct=round(100 * rates[d]) if d in rates else None))
        usable = [lv for lv in levels if lv["fill_pct"] is not None and lv["fill_pct"] >= 100 * FILL_MIN]
        pick = usable[-1] if usable else levels[0]
        if ceiling is not None and pick["price"] > ceiling:
            depth = 1 - ceiling / close
            own = fill_rates(history, (depth,)).get(depth)
            pick = dict(depth_pct=100 * depth, price=tick_floor(ceiling), own=True,
                        fill_pct=None if own is None else round(100 * own))
        pick["depth_pct"] = 100 * (1 - pick["price"] / close)  # from the close to the price actually shown
        max_yen = report["watchlist"].get("rules", {}).get("max_yen")
        row["lot_yen"] = round(pick["price"] * 100)
        row["over_yen"] = bool(max_yen) and row["lot_yen"] > max_yen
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
    key = {0: lambda x: x["screen_place"] if x["screen_place"] is not None else 10 ** 6,
           1: lambda x: x.get("gap_pct") if x.get("gap_pct") is not None else 99,
           2: lambda x: 0, 3: lambda x: 0}
    return sorted(rows, key=lambda x: (x["group"], key[x["group"]](x), x["code"]))


GROUPS = {0: "買ってもいい（自分で決めた買う条件を今日の終値で満たした）",
          1: "まだ待つ（条件まであと少しの順）",
          2: "今は買わない（保有中・保有期間中に決算・やめる条件に当たった）",
          3: "今日の値段がない"}
STATUS = dict(held="保有中", cancel="やめる条件に当たった", buy="条件を満たした", wait="条件待ち",
              buy_no_slot="条件を満たしたが枠がない", data_short="データ不足", price_missing="値段なし")


def label(row):
    code = row["code"][:4]
    return row["name"] if f"（{code}）" in row["name"] else f"{row['name']}（{code}）"


def stamp(made, preopen=None):
    """When the page was made and whether last night's US session is in it."""
    when = f"{made:%Y-%m-%d %H:%M}"
    if preopen is None:
        return (f"**作成 {when}（米国の取引の前の版）**：前夜の米国はまだ入っていない。"
                "朝7時の寄付き前確認の結果を入れて作り直す")
    checked = preopen["checked_at"][11:16]
    index_dates = [v["date"] for k, v in preopen.get("us", {}).items() if k != "DEXJPUS"]
    session = max(index_dates, default="")
    expected = preopen.get("expected_us_session", session)
    text = f"**作成 {when}（米国の取引の後の版）**："
    if session and session == expected:
        text += f"前夜の米国（{session[5:].replace('-', '/')}の終値、{checked} 取得）を反映"
    else:
        text += f"前夜の米国の指数終値は未確認（{checked} 時点）"
    if (unconfirmed := preopen.get("stale", []) + preopen.get("unavailable", [])):
        text += f"。{'・'.join(unconfirmed)} は {expected[5:].replace('-', '/')} の値がまだない"
    return text


WEEKDAYS = "月火水木金土日"


def short_day(d):
    return f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）"


def lead(day, rows, slots_free=None, next_sessions=None):
    buyable = [r for r in ordered(rows) if r["group"] == 0]
    buy = [label(r) for r in buyable]
    head = (f"{day} の終値で、買ってもいいのは{'・'.join(buy)}の{len(buy)}銘柄。" if buy
            else f"{day} の終値で、買う条件を満たした銘柄はない。")
    slots = f"監視は{len(rows)}銘柄、空き枠は{slots_free}。" if slots_free is not None else f"監視は{len(rows)}銘柄。"
    if buyable and slots_free:
        top = buyable[:slots_free]
        slots += (f"**指値を置くのは空き枠の数（{slots_free}）まで、上から順に**（{'・'.join(label(r) for r in top)}、"
                  f"100株ずつ全部約定して約{sum(r['lot_yen'] for r in top) / 10000:.0f}万円）。"
                  "それより多く置くと、約定が重なって枠と現金を超えることがある。")
    elif buyable:
        slots += "空き枠がないので、新しく買わない。"
    if next_sessions and len(next_sessions) >= 3:
        slots += (f"{short_day(next_sessions[0])}に買うと、売りの期限は{short_day(next_sessions[2])}の引け（3営業日目）。")
    return head + slots + "無理に買わない：指値に届かなければ見送る。引け後に作り、朝7時の寄付き前確認の結果を入れて作り直す。"


def cell(text):
    return str(text).replace("|", "／").replace("\n", " ")


def summary_row(n, row):
    name = label(row)
    if row["close"] is None:
        return f"| {n} | {name} | 値段なし | — | — | — | — | — | — | — |"
    judged = {0: "**買ってもいい**", 1: "待つ"}.get(row["group"], STATUS.get(row["status"], row["status"]))
    if row.get("earnings_in_plan"):
        judged += "（保有中に決算）"
    if row["cancel"]:
        judged = "やめる条件に当たった"
    earnings = row.get("next_earnings") or "—"
    if row["group"] in (0, 1):
        pick = row["pick"]
        limit = f"**{yen(pick['price'])}円**" if row["group"] == 0 else f"{yen(pick['price'])}円・条件を満たしてから"
        depth = f"−{pick['depth_pct']:.1f}%"
        hits = None if pick.get("fill_pct") is None else round(pick["fill_pct"] * row["fill_days"] / 100)
        fill = "—" if hits is None else f"{pick['fill_pct']}%（{hits}/{row['fill_days']}日）"
        lot = f"{row['lot_yen'] / 10000:.1f}万円" + ("（上限超え）" if row["over_yen"] else "")
        tp, sl = row["plan_prices"]
        return (f"| {n} | {name} | {judged} | {yen(row['close'])}円 | {limit}（{depth}） | {fill} | {lot} | "
                f"{yen(tp) + '円' if tp else 'なし'} | {yen(sl)}円 | {earnings} |")
    return f"| {n} | {name} | {judged} | {yen(row['close'])}円 | — | — | — | — | — | {earnings} |"


def ordered(rows):
    return [r for group in (0, 1, 2, 3) for r in rows if r["group"] == group]


def body(rows, market=()):
    order = ordered(rows)
    out = list(market) + ["## 一覧（買ってもいい順）", "",
           "| 順 | 銘柄 | 判定 | 終値 | 指値の目安（終値から） | 過去60日で届いた割合 | 100株の金額 | 利益確定の指値 | 損切りの逆指値 | 次の決算（推定） |",
           "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    out += [summary_row(n, r) for n, r in enumerate(order, 1)]
    out += ["", "「買ってもいい」は自分で決めた買う条件を終値で満たした銘柄で、翌営業日に指値を置き、届いた日だけ買う。"
            "「待つ」の指値は今日の終値から出した目安で、まだ置かない。買う条件は終値で判定するので、日中に安値だけが届いても条件を満たしたことにならない。"
            "条件を終値で満たした日に、その日の終値で計算し直してから置く。"
            "「過去60日で届いた割合」は、各日の終値から同じ割合で出した指値（呼値に切り下げ）より、翌日の安値が下まで来た日の割合。"
            "安値が指値とちょうど同じ日は、順番待ちで約定しないことがあるので数えない。指値に届いた割合で、利益が出た割合ではない。"
            "売りの値段は指値で買えた値段から計算した目安で、利益確定は切り下げ、損切りも切り下げ（買値の −5% より少し深い）。", ""]
    priced = [r for r in order if r.get("levels")]
    if priced:
        out += ["## 指値ごとの届きやすさ（過去60営業日で、翌日の安値がその値段より下まで来た割合）", "",
                "| 銘柄 | " + " | ".join(f"終値 −{100 * d:g}%" for d in DEPTHS) + " | 20日平均 | 20日の安値 |",
                "| --- | " + " | ".join("---" for _ in DEPTHS) + " | --- | --- |"]
        for r in priced:
            levels = " | ".join(f"{yen(lv['price'])}円・{lv['fill_pct']}%" if lv["fill_pct"] is not None
                                else f"{yen(lv['price'])}円" for lv in r["levels"])
            sma = f"{yen(r['sma20'])}円" if r["sma20"] else "—"
            low = f"{yen(r['low20'])}円" if r["low20"] else "—"
            out.append(f"| {label(r)} | {levels} | {sma} | {low} |")
        out.append("")
    out += ["## 買う条件・やめる理由・メモ", "",
            "| 銘柄 | 買う条件（終値で判定） | 監視をやめる値段・期限 | やめる理由（朝に確かめる） | メモ |",
            "| --- | --- | --- | --- | --- |"]
    for r in order:
        conds = "・".join(f"{c['label']}{'（済）' if c['met'] else '（まだ）'}" for c in r["conditions"]) or "—"
        breaks = "／".join(r["breaks"]) or "—"
        extra = [f"開示：{d.get('title') or d}" for d in r["disclosures"][:2]]
        note = "。".join([r.get("note") or ""] + extra).strip("。") or "—"
        terms = r.get("cancel_terms") or {}
        stop = "・".join(x for x in (f"終値 {yen(terms['below'])}円割れ" if terms.get("below") else "",
                                     f"{terms['until']} まで" if terms.get("until") else "") if x) or "—"
        out.append(f"| {label(r)} | {cell(conds)} | {cell(stop)} | {cell(breaks)} | {cell(note)} |")
    return out + ["", f"注：{NOTE}"]


def lines(day, rows, slots_free=None, market=(), made_line=None, next_sessions=None):
    head = [made_line, ""] if made_line else []
    return [f"# 監視リスト：買ってもいい順と指値の目安（{day} の終値）", ""] + head \
        + [lead(day, rows, slots_free, next_sessions), ""] + body(rows, market)


def current_rows(report, watchlist_path, bars, day, supply_root="data/supply"):
    """The check's rows for the stocks still watched, plus a row judged here for each one added after the check.

    The added ones are judged on the cached daily closes (``watchlist.evaluate``); their next results date is
    estimated from the cached financial summaries, which may be two sessions behind.
    """
    from . import watchlist as watch

    rules, entries = watch.load(watchlist_path)
    active = [e for e in entries if e.removed_on is None and e.added_on <= day]
    by_code = {r["code"]: r for r in report["watchlist"]["entries"]}
    held = {p["code"] for p in report.get("positions", []) if not p.get("sold_on")}
    slots = report["watchlist"].get("slots_free")
    rows = []
    for e in active:
        if e.code in by_code:
            rows.append(by_code[e.code])
            continue
        closes = [(b[0], b[5], b[4]) for b in bars.get(e.code, [])]
        rows.append(watch.evaluate(e, day, closes, slots or 0, held, earnings_from_cache(supply_root, e.code, day),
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


def make(reports_dir, watchlist_path, cache, day, out_dir, supply_root="data/supply", made=None, next_sessions=None):
    """Write ``<out_dir>/<day>.md`` (the page) and ``<day>-doc.md`` (lead and body, for the doc under its title)."""
    day = date.fromisoformat(str(day))
    report = json.loads((Path(reports_dir) / f"{day}.json").read_text(encoding="utf-8"))
    entries = json.loads(Path(watchlist_path).read_text(encoding="utf-8")).get("entries", [])
    codes = sorted({r["code"] for r in report["watchlist"]["entries"]}
                   | {e["code"] for e in entries if not e.get("removed_on")})
    bars = recent_bars(cache, codes, day)
    live = dict(report, watchlist=dict(report["watchlist"], entries=current_rows(report, watchlist_path, bars, day,
                                                                                 supply_root)))
    active = [e for e in entries if not e.get("removed_on")]
    from . import daily_picks

    top = daily_picks.load(reports_dir, day) or {}
    rows = build(live, active, bars, {r["code"]: r["place"] for r in top.get("entries", []) + top.get("reserve", [])})
    slots = report["watchlist"].get("slots_free")
    from . import watch_market

    found = watch_market.sectors(supply_root, day)
    preopen = watch_market.next_preopen(reports_dir, day)
    market = watch_market.lines(report.get("market"), preopen, ordered(rows), found.get, label,
                                watch_market.response())
    from .market import JAPAN

    made_line = stamp(made or datetime.now(JAPAN.timezone), preopen)
    target = Path(out_dir) / f"{day}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines(day, rows, slots, market, made_line, next_sessions)) + "\n", encoding="utf-8")
    (Path(out_dir) / f"{day}-doc.md").write_text(
        "\n".join([made_line, "", lead(day, rows, slots, next_sessions), ""] + body(rows, market)) + "\n",
        encoding="utf-8")
    return target
