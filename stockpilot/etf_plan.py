"""The ETF plan of the user's long-term money (the user, 2026-12-24): a total split over a few monthly rounds into
domestic-listed ETFs by fixed weights (TOPIX 50%, high dividend 20%, all-world 30%; three months).

``data/etf/plan.json`` (personal, outside git) holds the total, the months of the rounds, the funds with their weights
and the purchases. A purchase is written only when the user tells of one (``etf-plan buy``), never from the broker's
files on its own. The report says how much of each fund to buy this month: what is left of its target, spread over the
rounds left (none when this month's buy of that fund is done), at the last close; and what is held, at that close.
"""

from datetime import date
import json
import math
from pathlib import Path

from .files import publish

WORST_12M = -23.9  # the TOPIX ETF's worst 12 months in the ten years of data/swing (long-term result-v1.md)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, plan):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    publish(Path(path), json.dumps(plan, ensure_ascii=False, indent=1) + "\n")


def code5(code):
    code = str(code).strip()
    return code + "0" if len(code) == 4 else code


def buy(plan, code, day, units, price):
    code = code5(code)
    if code not in {f["code"] for f in plan["funds"]}:
        raise ValueError(f"{code[:4]} is not a fund of the plan")
    if units <= 0 or price <= 0:
        raise ValueError("units and price must be positive")
    entry = dict(code=code, day=str(day), units=int(units), price=float(price))
    plan.setdefault("bought", []).append(entry)
    return entry


def rounds_left(plan, today):
    """The rounds from this month to the last (all of them before the first; one, to catch up, after the last)."""
    months, now = plan["months"], f"{today:%Y-%m}"
    if now < months[0]:
        return len(months)
    if now > months[-1]:
        return 1
    return len([m for m in months if m >= now])


def rows(plan, prices, today):
    """Per fund: target, spent, units held, this month's amount and units (0 when done this month), price, value."""
    left, now = rounds_left(plan, today), f"{today:%Y-%m}"
    out = []
    for f in plan["funds"]:
        mine = [b for b in plan.get("bought", []) if b["code"] == f["code"]]
        target = plan["total"] * f["weight"]
        spent = sum(b["units"] * b["price"] for b in mine)
        units = sum(b["units"] for b in mine)
        done = any(b["day"][:7] == now for b in mine) and now <= plan["months"][-1]
        price = prices.get(f["code"])
        amount = 0.0 if done else max(target - spent, 0.0) / left
        out.append(dict(fund=f, target=target, spent=spent, units=units, done=done, price=price, amount=amount,
                        buy=math.floor(amount / price) if price and amount > 0 else 0,
                        value=units * price if price else None))
    return out


def yen(x):
    return f"{x:,.0f}"


def unit_price(x):
    return f"{x:,.0f}" if float(x).is_integer() else f"{x:,.1f}"


def page(plan, prices, today, price_day):
    months, now = plan["months"], f"{today:%Y-%m}"
    weights = "・".join(f"{f['short']} {f['weight'] * 100:.0f}%" for f in plan["funds"])
    when = "・".join(f"{int(m[5:])}月" for m in months)
    rs = rows(plan, prices, today)
    step = months.index(now) + 1 if now in months else None
    out = [f"{today:%Y-%m-%d} の確認。{yen(plan['total'])}円を{len(months)}回（{when}）に分けて、{weights} で買う"
           f"（利用者が{plan.get('decided', '')}に決定）。値段は {price_day} の終値。", ""]
    title = f"今月（{step}回目／{len(months)}回）に買う分" if step else ("最初の回の前" if now < months[0] else "残りを買う分")
    out += [f"## {title}", "",
            "| ETF | 割合 | 目標の金額 | 買った金額 | 今月買う金額 | 値段 | 今月買う口数 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in rs:
        f = r["fund"]
        price = f"{unit_price(r['price'])}円" if r["price"] else "—"
        amount = "今月分は済み" if r["done"] else f"{yen(r['amount'])}円"
        units = "—" if r["done"] else (f"{r['buy']:,}口（{yen(r['buy'] * r['price'])}円）" if r["price"] else "—")
        out.append(f"| {f['name']}（{f['code'][:4]}） | {f['weight'] * 100:.0f}% | {yen(r['target'])}円 | {yen(r['spent'])}円 | "
                   f"{amount} | {price} | {units} |")
    total_buy = sum(r["buy"] * r["price"] for r in rs if r["price"] and not r["done"])
    out += ["", f"今月買う合計：{yen(total_buy)}円。口数は1口単位で切り捨て（売買単位が10口のETFなら、10口単位に直す）。", ""]
    held = [r for r in rs if r["units"]]
    if held:
        value = sum(r["value"] or 0 for r in held)
        spent = sum(r["spent"] for r in held)
        out += ["## 持っている分", "", "| ETF | 口数 | 平均の買値 | 今の値段 | 評価額 | 損益 | 今の割合 |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for r in held:
            v = r["value"]
            out.append(f"| {r['fund']['name']}（{r['fund']['code'][:4]}） | {r['units']:,} | {unit_price(round(r['spent'] / r['units'], 1))}円 | "
                       + (f"{unit_price(r['price'])}円 | {yen(v)}円 | {v - r['spent']:+,.0f}円 | {100 * v / value:.0f}% |" if v else "— | — | — | — |"))
        out += ["", f"合計：買った金額 {yen(spent)}円、評価額 {yen(value)}円（{value - spent:+,.0f}円、{100 * (value / spent - 1):+.1f}%）。"
                "分配金は数えない。", ""]
    out += ["## 買う予定", "", "| 回 | 月 | 状態 |", "| --- | --- | --- |"]
    bought_months = {b["day"][:7] for b in plan.get("bought", [])}
    for i, m in enumerate(months, 1):
        state = ("済み" if m in bought_months else "買っていない") if m < now else (
            "今月" + ("（一部済み）" if m in bought_months else "") if m == now else "これから")
        out.append(f"| {i} | {m[:4]}年{int(m[5:])}月 | {state} |")
    out += ["", "## 決めていること", "",
            "- 月に1回、その月のうちに買う。買う日の値動きは気にしない（下がっても上がっても同じ金額）。",
            "- 毎日の値動きでは売らない。売るのはお金が必要なときだけ。",
            "- 1年に1回（12月）、割合が目標から10ポイント以上ずれていたら、目標の割合に戻す。",
            "- NISA の成長投資枠が使えるなら、そこで買う（値上がり益と分配金に税金がかからない）。",
            f"- 悪い年は、12か月で −{abs(WORST_12M):.0f}%（TOPIX連動ETFの過去10年で一番悪い12か月）くらい下がり得る。",
            "- 買った口数と値段を知らせてもらえれば、記録してこの表に入れる。", ""]
    return "\n".join(out) + "\n"


def last_prices(swing_root, codes, today):
    """The last raw close on or before ``today`` per code, and its day (looking back up to two weeks)."""
    from datetime import timedelta
    from .swing_data import load as load_bars

    _, bars, _, _ = load_bars(swing_root, today - timedelta(days=14), today)
    prices, day = {}, None
    for d, rows_ in bars():
        for c in codes:
            b = rows_.get(c)
            if b and (b[6] or b[3]):
                prices[c] = b[6] if b[6] is not None else b[3]
                day = d
    return prices, day


def make(today, plan_path, out_dir, swing_root="data/swing"):
    plan = load(plan_path)
    prices, day = last_prices(swing_root, [f["code"] for f in plan["funds"]], today)
    target = Path(out_dir) / f"{today}-etf.md"
    publish(target, page(plan, prices, today, day))
    return target
