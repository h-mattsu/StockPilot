"""The user's own trades, from the broker's order history CSV files (``data/stockorder(JP)_YYYYMMDD*.csv``).

The broker's export (Rakuten Securities, "注文照会" as CSV) lists every order: placed, filled, cancelled or not
filled. Each file covers the days the user chose to export and files overlap, so an order is identified by its day,
time, number, code and side, and the newest file's row wins (a waiting order may be filled later). An order good for
several days has a row per session in one file (the carried one, "繰越", and the finished session's): they are one order,
whose fills are added up and whose state is the waiting row's (``merge``).

Filled buys and sells are matched per code at the average cost (as the broker's specific account does): a sale
closes shares at the running average of the shares held, and the purchase fees go with the shares sold in
proportion; sales of one position on the same day are one trade. Rates are after fees. A trade sold on the day of its first purchase is a day trade; any other is carried. The fees are the
broker's column (zero for odd lots, and for every trade once the user moved to a zero-fee plan); taxes are left out.

Only arithmetic on what the user did, to see after 30-50 trades whether the way of trading earns anything: a few
weeks of results are mostly chance, and one large loss can undo many small gains.
"""

from datetime import date, datetime
import csv
import json
import re
from pathlib import Path

PATTERN = "stockorder(JP)_*.csv"
NOTE = ("損益は約定の値段と手数料だけで計算し、税は含めない。同じ銘柄を何回かに分けて買った場合は平均の値段で数える"
        "（特定口座と同じ）。数週間・数十回の結果は偶然で大きくぶれる。方法の良し悪しは30〜50回を超えてから見る")


def number(text):
    text = (text or "").replace(",", "").strip()
    return None if text in ("", "-", "成行") else float(text)


def read_file(path):
    raw = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "cp932"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path}: 文字コードを読めません")
    return list(csv.DictReader(text.splitlines()))


def file_day(path):
    found = re.search(r"_(\d{8})", Path(path).name)
    if not found:
        raise ValueError(f"{path}: ファイル名に日付（YYYYMMDD）がありません")
    return datetime.strptime(found.group(1), "%Y%m%d").date()


def order_time(text, exported):
    """``"12/17 14:37:59"`` in the year of the export (the year before for a month after the export's)."""
    stamp = datetime.strptime(text.strip(), "%m/%d %H:%M:%S")
    year = exported.year - (1 if stamp.month > exported.month else 0)
    return stamp.replace(year=year)


def stop_yen(text):
    """The trigger of a stop order ("市場価格が2,420円以下なら成行に訂正"), or None."""
    found = re.search(r"([\d,.]+)\s*円", text or "")
    return float(found[1].replace(",", "")) if found else None


def merge(rows):
    """One order from its rows in one file. Each row tells one session's fills; together never more than was ordered."""
    live = next((r for r in rows if r["live"]), None)
    done = [r for r in rows if r["filled"] and r["price"] is not None]
    out = dict(live or (done or rows)[0])
    if len(done) > 1 or (done and live and done[0] is not live):
        total = sum(r["filled"] for r in done)
        ordered = max(r["ordered"] for r in rows)
        if total > ordered:  # the rows repeat the same fills
            done = [max(done, key=lambda r: r["filled"])]
            total = done[0]["filled"]
        out.update(filled=total, price=sum(r["filled"] * r["price"] for r in done) / total, ordered=ordered,
                   fee=sum(r["fee"] for r in done))
    return out


def load(folder):
    """Every order of every export in ``folder``, newest file first wins; sorted by time."""
    paths = sorted(Path(folder).glob(PATTERN), key=lambda p: (file_day(p), p.stat().st_mtime))
    orders = {}
    for path in paths:
        exported, found = file_day(path), {}
        for row in read_file(path):
            when = order_time(row["注文日時"], exported)
            code = row["銘柄コード・市場"].split()[0]
            key = (when.isoformat(), row["注文番号"], code, row["売買"])
            expires = re.fullmatch(r"\s*(\d{4})/(\d{1,2})/(\d{1,2})\s*", row.get("注文期限") or "")
            found.setdefault(key, []).append(dict(
                at=when, number=row["注文番号"], code=code, name=row["銘柄"], side="buy" if row["売買"] == "買付" else "sell",
                status=row["状況"], method=row["注文方法"], stop=(row.get("逆指値条件") or "-") != "-",
                odd_lot=row["注文方法"] == "単元未満", ordered=number(row["注文数量[株/口]"]) or 0,
                filled=number(row["約定数量[株/口]"]) or 0, price=number(row["約定単価[円]"]),
                limit=row["注文単価[円]"], fee=number(row["手数料[円]"]) or 0, file=path.name,
                live=row["状況"].startswith("執行"), condition=row.get("執行条件"), stop_yen=stop_yen(row.get("逆指値条件")),
                limit_yen=number(row["注文単価[円]"]), expires=date(*map(int, expires.groups())) if expires else None))
        orders.update({key: merge(rows) for key, rows in found.items()})
    return sorted(orders.values(), key=lambda o: (o["at"], o["number"])), [p.name for p in paths]


def weekdays(first, last):
    return sum(1 for n in range(1, (last - first).days + 1) if date.fromordinal(first.toordinal() + n).weekday() < 5)


def match(orders):
    """Closed trades (one per sale) and the positions still open."""
    held, trades = {}, []
    for o in orders:
        if not o["filled"] or o["price"] is None:
            continue
        p = held.setdefault(o["code"], dict(code=o["code"], name=o["name"], shares=0.0, average=0.0, fees=0.0,
                                            since=None, odd_lot=False, buys=[]))
        if o["side"] == "buy":
            if p["shares"] == 0:
                p.update(since=o["at"], buys=[], odd_lot=False)
            p["average"] = (p["shares"] * p["average"] + o["filled"] * o["price"]) / (p["shares"] + o["filled"])
            p["shares"] += o["filled"]
            p["fees"] += o["fee"]
            p["odd_lot"] = p["odd_lot"] or o["odd_lot"]
            p["buys"].append(o["at"])
            continue
        if p["shares"] <= 0:
            trades.append(dict(code=o["code"], name=o["name"], sold_at=o["at"], shares=o["filled"], unmatched=True))
            continue
        shares = min(o["filled"], p["shares"])
        buy_fee = p["fees"] * shares / p["shares"]
        gross = (o["price"] - p["average"]) * shares
        stops = [s for s in orders if s["code"] == o["code"] and s["side"] == "sell" and s["stop"]
                 and p["since"] <= s["at"] <= o["at"]]
        held_days = weekdays(p["since"].date(), o["at"].date())
        last = trades[-1] if trades else None
        if (last and not last.get("unmatched") and last["code"] == o["code"] and last["bought_at"] == p["since"]
                and last["sold_at"].date() == o["at"].date()):
            # One position sold in pieces on the same day is one trade.
            last["sell_price"] = round((last["sell_price"] * last["shares"] + o["price"] * shares) / (last["shares"] + shares), 2)
            last["shares"] += shares
            last["sold_at"] = o["at"]
            last["cost_yen"] = round(p["average"] * last["shares"])
            last["gross_yen"] += round(gross)
            last["fee_yen"] += round(buy_fee + o["fee"])
            last["net_yen"] = last["gross_yen"] - last["fee_yen"]
            last["return_pct"] = round(100 * last["net_yen"] / last["cost_yen"], 2)
            last["stop_order"] = last["stop_order"] or bool(stops)
            p["fees"] -= buy_fee
            p["shares"] -= shares
            continue
        trades.append(dict(
            code=o["code"], name=o["name"], bought_at=p["since"], sold_at=o["at"], shares=shares,
            buy_price=round(p["average"], 2), sell_price=o["price"], cost_yen=round(p["average"] * shares),
            gross_yen=round(gross), fee_yen=round(buy_fee + o["fee"]), net_yen=round(gross - buy_fee - o["fee"]),
            return_pct=round(100 * (gross - buy_fee - o["fee"]) / (p["average"] * shares), 2), held_sessions=held_days,
            kind="day" if held_days == 0 else "carried", odd_lot=p["odd_lot"], stop_order=bool(stops)))
        p["fees"] -= buy_fee
        p["shares"] -= shares
    open_positions = [dict(code=p["code"], name=p["name"], shares=p["shares"], average=round(p["average"], 2),
                           since=str(p["since"].date())) for p in held.values() if p["shares"] > 0]
    return trades, open_positions


def stats(trades):
    if not trades:
        return dict(n=0)
    net = [t["net_yen"] for t in trades]
    pct = [t["return_pct"] for t in trades]
    gross = sum(t["gross_yen"] for t in trades)
    fees = sum(t["fee_yen"] for t in trades)
    best = max(net)
    worst = min(trades, key=lambda t: t["net_yen"])
    run = longest = 0
    for t in trades:
        run = run + 1 if t["net_yen"] < 0 else 0
        longest = max(longest, run)
    return dict(n=len(trades), wins=sum(v > 0 for v in net), win_pct=round(100 * sum(v > 0 for v in net) / len(net), 1),
                net_yen=sum(net), gross_yen=gross, fee_yen=fees,
                fee_share_pct=round(100 * fees / gross, 1) if gross > 0 else None,
                mean_yen=round(sum(net) / len(net)), mean_return_pct=round(sum(pct) / len(pct), 2),
                best_yen=best, worst_yen=worst["net_yen"], worst_return_pct=worst["return_pct"],
                net_without_best_yen=sum(net) - best, losing_streak=longest,
                stop_order_pct=round(100 * sum(t["stop_order"] for t in trades) / len(trades), 1))


def summary(folder, max_shares=None, max_yen=None):
    orders, files = load(folder)
    trades, open_positions = match(orders)
    closed = sorted((t for t in trades if not t.get("unmatched")), key=lambda t: t["sold_at"])
    unmatched = [t for t in trades if t.get("unmatched")]
    days = {}
    for t in closed:
        d = days.setdefault(str(t["sold_at"].date()), dict(n=0, net_yen=0, fee_yen=0))
        d["n"] += 1
        d["net_yen"] += t["net_yen"]
        d["fee_yen"] += t["fee_yen"]
    over = [t for t in closed if (max_shares and t["shares"] > max_shares and not t["odd_lot"])
            or (max_yen and t["cost_yen"] > max_yen)]
    buys = [o for o in orders if o["side"] == "buy" and not o["live"]]
    return dict(files=files, first=str(orders[0]["at"].date()) if orders else None,
                last=str(orders[-1]["at"].date()) if orders else None,
                all=stats(closed), day=stats([t for t in closed if t["kind"] == "day"]),
                carried=stats([t for t in closed if t["kind"] == "carried"]),
                by_day=days, trades=closed, open=open_positions, over_limit=over,
                buy_orders=len(buys), buy_filled=sum(o["filled"] > 0 for o in buys),
                unmatched=[dict(code=t["code"], name=t["name"], sold_at=str(t["sold_at"]), shares=t["shares"])
                           for t in unmatched],
                limits=dict(max_shares=max_shares, max_yen=max_yen), note=NOTE)


def yen(v):
    return f"{v:+,}円" if v else "0円"


def label(code, name):
    return f"{name}（{code[:4]}）"


def stat_line(title, s):
    if not s.get("n"):
        return f"- {title}：なし"
    fee = f"、手数料 {s['fee_yen']:,}円（値上がり分の{s['fee_share_pct']}%）" if s["fee_yen"] and s["fee_share_pct"] else ""
    return (f"- {title}：{s['n']}回、勝ち {s['wins']}回（{s['win_pct']}%）、損益 {yen(s['net_yen'])}（1回平均 "
            f"{yen(s['mean_yen'])}・{s['mean_return_pct']:+.2f}%）、最悪 {yen(s['worst_yen'])}（{s['worst_return_pct']:+.2f}%）"
            f"{fee}")


def lines(result):
    s = result["all"]
    out = [f"# 自分の取引のまとめ（{result['first']}〜{result['last']}）", ""]
    out += ["## 全体", stat_line("売り終わった取引", s), stat_line("その日のうちに売った（日計り）", result["day"]),
            stat_line("翌日以降に売った（持ち越し）", result["carried"])]
    if s.get("n"):
        out += [f"- 一番大きい勝ち {yen(s['best_yen'])} を除くと {yen(s['net_without_best_yen'])}。連続の負けは最長 {s['losing_streak']}回",
                f"- 売る前に損切りの逆指値を置いていた取引：{s['stop_order_pct']}%",
                f"- 買いの注文 {result['buy_orders']}件のうち約定 {result['buy_filled']}件"]
        if s["n"] < 30:
            out.append(f"- まだ {s['n']}回。方法の良し悪しは30〜50回を超えてから見る")
    out += ["", "## 日ごとの損益"]
    out += [f"- {d}：{v['n']}回 {yen(v['net_yen'])}" + (f"（手数料 {v['fee_yen']:,}円）" if v["fee_yen"] else "")
            for d, v in sorted(result["by_day"].items())]
    out += ["", "## 取引（売った順）", "| 買った日 | 売った日 | 銘柄 | 株数 | 買値 | 売値 | 手数料込みの率 | 手数料 | 損益 | 損切りの注文 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t in result["trades"]:
        out.append(f"| {t['bought_at']:%m/%d} | {t['sold_at']:%m/%d} | {label(t['code'], t['name'])} | {t['shares']:g}"
                   f"{'（単元未満）' if t['odd_lot'] else ''} | {t['buy_price']:,} | {t['sell_price']:,} | "
                   f"{t['return_pct']:+.2f}% | {t['fee_yen']:,} | {yen(t['net_yen'])} | {'あり' if t['stop_order'] else 'なし'} |")
    if result["open"]:
        out += ["", "## まだ持っているもの（CSV の範囲で）"]
        out += [f"- {label(p['code'], p['name'])}：{p['shares']:g}株、平均 {p['average']:,}円（{p['since']} から）"
                for p in result["open"]]
    if result["over_limit"]:
        limits = result["limits"]
        out += ["", f"## 決めた上限（1銘柄 {limits['max_shares']}株・{limits['max_yen']:,}円）を超えた取引"]
        out += [f"- {t['sold_at']:%m/%d} {label(t['code'], t['name'])}：{t['shares']:g}株・{t['cost_yen']:,}円"
                for t in result["over_limit"]]
    if result["unmatched"]:
        out += ["", "## 買いが CSV にない売り（それより前に買った分。損益に入れていない）"]
        out += [f"- {u['sold_at'][:10]} {label(u['code'], u['name'])} {u['shares']:g}株" for u in result["unmatched"]]
    out += ["", f"読んだファイル：{', '.join(result['files'])}", "", f"注：{result['note']}"]
    return out


def write(result, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text("\n".join(lines(result)) + "\n", encoding="utf-8")
    (out / "trades.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str) + "\n",
                                     encoding="utf-8")
    return out / "report.md"
