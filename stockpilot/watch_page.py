"""The watchlist as a page to read away from the desk: which stocks may be bought, in order, and at what limit.

Built after the evening holdings check (``data/holdings/reports/<day>.json``, its ``watchlist`` section) from the
daily bars cache (``data/swing``), and written as Markdown to ``data/watch/<day>.md``. The daily run copies it into
the user's Docs artifact (``publish``).

The order and the prices are arithmetic, not a validated method:

- Order: first the stocks whose own buy conditions were met on the close (not held, no results expected while held,
  no reason to stop watching), the one furthest below its 20-day average first; then those still waiting, the one
  closest to its condition first; then the rest.
- Limit prices: below the close by 0.5%, 1%, 2% and 3%, each with the share of the last 60 sessions in which the
  next day's low went below that depth (so a limit there would have filled). The suggested limit is the deepest one
  that filled on at least ``FILL_MIN`` of those days, never above the user's own "at or below" price. Buying lower
  on the day was not better on average in mini-swing-v1 (limit buys at -1%/-2% kept about the same mean); a lower
  limit buys cheaper when it fills and more often does not fill, which suits "no need to buy".
"""

from datetime import date, timedelta
from math import floor
from pathlib import Path
import json

DEPTHS = (0.005, 0.01, 0.02, 0.03)
LOOKBACK = 60
FILL_MIN = 0.4
TICKS = ((3000, 1), (5000, 5), (30000, 10), (50000, 50), (300000, 100))  # TSE standard; finer ones also accept these
NOTE = ("並び順と指値は計算で出した目安で、検証して効果を確かめたものではない。安い指値ほど約定したときの値段は良いが、"
        "約定しない日が増える（買わない日があってよい）。過去の検証（mini-swing-v1）では、前日の終値より1〜2%下の指値で買っても、"
        "寄付きで買う場合と1回あたりの平均はほぼ同じだった。売りの条件は監視リストに決めた値（利益確定の指値・損切りの逆指値・期限）を、"
        "指値で買えた値段から計算したもの")


def tick_floor(price):
    step = next((s for limit, s in TICKS if price <= limit), 500)
    return floor(price / step) * step


def yen(v):
    return f"{v:,.0f}" if v == int(v) else f"{v:,.1f}"


def recent_bars(cache, codes, day, sessions=LOOKBACK + 25):
    """``{code: [(date, open, high, low, close), ...]}`` for the sessions up to ``day`` (today's yen)."""
    from .swing_data import load

    _, bars, _, _ = load(cache, day - timedelta(days=sessions * 2), day)
    out = {c: [] for c in codes}
    for d, rows in bars():
        for c in codes:
            b = rows.get(c)
            if b and None not in b[:4]:
                out[c].append((d, b[0], b[1], b[2], b[3]))
    return {c: v[-sessions:] for c, v in out.items()}


def fill_rates(bars, depths=DEPTHS, lookback=LOOKBACK):
    """Share of the last ``lookback`` days whose next low went below the day's close by each depth."""
    pairs = list(zip(bars[:-1], bars[1:]))[-lookback:]
    if not pairs:
        return {}
    return {d: sum(nxt[3] < now[4] * (1 - d) for now, nxt in pairs) / len(pairs) for d in depths}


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


def own_ceiling(entry):
    return entry.get("buy", {}).get("at_or_below")


def plan_prices(price, plan):
    target = tick_floor(price * (1 + plan["target_pct"] / 100)) if plan.get("target_pct") is not None else None
    stop = tick_floor(price * (1 + plan["stop_pct"] / 100))
    return target, stop


def build(report, watch_entries, bars):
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
        close = r.get("close")
        row = dict(code=r["code"], name=r["name"], status=r["status"], close=close, sma20=sma20, low20=low20,
                   conditions=r["conditions"], cancel=r["cancel"], breaks=r.get("breaks", []),
                   next_earnings=r.get("next_earnings"), earnings_in_plan=r.get("earnings_in_plan"),
                   disclosures=r.get("disclosures", []), plan=r["plan"], size=r.get("size"), note=entry.get("note"))
        if close is None:
            row["group"] = 3
            rows.append(row)
            continue
        ceiling = own_ceiling(entry)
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
        row.update(levels=levels, pick=pick, plan_prices=plan_prices(pick["price"], r["plan"]),
                   below_sma_pct=None if sma20 is None else 100 * (close / sma20 - 1), gap_pct=condition_gap(r, entry.get("buy", {})))
        if r["status"] == "buy" and not r.get("earnings_in_plan") and not r["cancel"]:
            row["group"] = 0
        elif r["status"] == "wait" and not r.get("earnings_in_plan") and not r["cancel"]:
            row["group"] = 1
        else:
            row["group"] = 2
        rows.append(row)
    key = {0: lambda x: x.get("below_sma_pct") if x.get("below_sma_pct") is not None else 99,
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


def entry_lines(n, row):
    out = [f"### {n}. {label(row)}"]
    if row["close"] is None:
        return out + ["- 今日の終値が取れなかった"]
    conds = "・".join(f"{c['label']}{'（済）' if c['met'] else '（まだ）'}" for c in row["conditions"])
    sma = f"、20日平均 {yen(row['sma20'])}円（終値は {row['below_sma_pct']:+.1f}%）" if row["sma20"] else ""
    out.append(f"- 終値 {yen(row['close'])}円{sma}。買う条件：{conds}")
    if row["group"] in (0, 1):
        pick = row["pick"]
        why = (f"自分で決めた買う条件の値段。終値から {pick['depth_pct']:.1f}% 下で、過去{LOOKBACK}日では"
               f"{pick['fill_pct']}%の日に翌日の安値が届いた" if pick.get("own") else
               f"過去{LOOKBACK}日で{pick['fill_pct']}%の日に届いた深さ")
        tp, sl = row["plan_prices"]
        sell = (f"買えたら：利益確定の指値 {yen(tp)}円（+{row['plan']['target_pct']:g}%）・" if tp else "買えたら：") + \
            f"損切りの逆指値 {yen(sl)}円（−{abs(row['plan']['stop_pct']):g}%）・{row['plan']['max_sessions']}営業日目まで"
        if row["group"] == 0:
            out.append(f"- **指値の目安：{yen(pick['price'])}円**（終値の −{pick['depth_pct']:.1f}%、{why}）。届かなければ買わない")
        else:
            out.append(f"- 指値を置いておくなら：{yen(pick['price'])}円（{why}）" if pick.get("own") else
                       f"- 条件を満たしたら、指値の目安：{yen(pick['price'])}円（{why}）")
        out.append("- 指値ごとの届きやすさ（過去{0}日、翌日の安値がその値段より下だった割合）：".format(LOOKBACK)
                   + "、".join(f"{yen(lv['price'])}円（−{lv['depth_pct']:g}%）{lv['fill_pct']}%" for lv in row["levels"]
                              if lv["fill_pct"] is not None))
        out.append(f"- {sell}")
        if row["low20"]:
            out.append(f"- 参考：20日の安値 {yen(row['low20'])}円")
    else:
        out.append(f"- 状態：{STATUS.get(row['status'], row['status'])}"
                   + ("。保有期間中に決算が来る" if row.get("earnings_in_plan") else "")
                   + ("。" + "・".join(row["cancel"]) if row["cancel"] else ""))
    if row.get("next_earnings"):
        out.append(f"- 次の決算 {row['next_earnings']}ごろ（推定）")
    if row["breaks"]:
        out.append("- やめる理由（朝に確かめる）：" + "／".join(row["breaks"]))
    for d in row["disclosures"][:3]:
        out.append(f"- 開示：{d.get('title') or d}")
    if row.get("note"):
        out.append(f"- メモ：{row['note']}")
    return out


def lead(day, rows, slots_free=None):
    buy = [label(r) for r in rows if r["group"] == 0]
    head = (f"{day} の終値で、買ってもいいのは{'・'.join(buy)}の{len(buy)}銘柄。" if buy
            else f"{day} の終値で、買う条件を満たした銘柄はない。")
    slots = f"空き枠は{slots_free}。" if slots_free is not None else ""
    return head + slots + "無理に買わない：指値に届かなければ見送る。毎日の引け後の自動実行で更新する。"


def body(rows):
    out, n = [], 0
    for group in (0, 1, 2, 3):
        members = [r for r in rows if r["group"] == group]
        if not members:
            continue
        out += [f"## {GROUPS[group]}", ""]
        for row in members:
            n += 1
            out += entry_lines(n, row) + [""]
    return out + [f"注：{NOTE}"]


def lines(day, rows, slots_free=None):
    return [f"# 監視リスト：買ってもいい順と指値の目安（{day} の終値）", "", lead(day, rows, slots_free), ""] + body(rows)


def make(reports_dir, watchlist_path, cache, day, out_dir):
    """Write ``<out_dir>/<day>.md`` (the page) and ``<day>-doc.md`` (lead and body, for the doc under its title)."""
    report = json.loads((Path(reports_dir) / f"{day}.json").read_text(encoding="utf-8"))
    entries = json.loads(Path(watchlist_path).read_text(encoding="utf-8")).get("entries", [])
    codes = [r["code"] for r in report["watchlist"]["entries"]]
    rows = build(report, entries, recent_bars(cache, codes, date.fromisoformat(str(day))))
    slots = report["watchlist"].get("slots_free")
    target = Path(out_dir) / f"{day}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines(day, rows, slots)) + "\n", encoding="utf-8")
    (Path(out_dir) / f"{day}-doc.md").write_text("\n".join([lead(day, rows, slots), ""] + body(rows)) + "\n",
                                                 encoding="utf-8")
    return target
