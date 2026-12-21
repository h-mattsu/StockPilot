"""What the user has to do today about each stock held, shown before any new purchase (2026-12-20, outside review).

Three things are kept apart: the plan recorded for the purchase (``holdings.json``; later changes to the standard terms
never touch it), the sell orders in the newest order CSV with the day it was exported, and whether those orders are in
force now, which no CSV can tell. A limit with a stop that runs until the deadline does not sell at the deadline's
close: that needs an order of its own, and it counts as placed only when the CSV shows it.
"""

from collections import Counter
from datetime import date

from .holdings import limit_price, stop_price
from .names import label

WEEKDAYS = "月火水木金土日"
NEAR = 0.002  # an order within 0.2% of the plan's price is the same price up to the tick


def short_day(d):
    return f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）"


def money(v):
    v = float(v)
    return f"{v:,.0f}" if abs(v - round(v)) < 0.05 else f"{v:,.1f}"


def deadline(position, sessions, today):
    """``(which session today is, the last session)``, each None when the trading days are not known that far."""
    limit = (position.plan or {}).get("max_sessions")
    if not sessions or today is None or sessions[0] > position.bought_on:
        return None, None
    ahead = [s for s in sessions if s >= position.bought_on]
    number = sum(s <= today for s in ahead)
    return number, ahead[limit - 1] if limit and len(ahead) >= limit else None


def live_sells(orders, code, today):
    return [o for o in orders if o["code"][:4] == code[:4] and o["side"] == "sell" and o["live"]
            and (today is None or o["expires"] is None or o["expires"] >= today)]


def at_close(order):
    return "引" in (order.get("condition") or "") and "寄" not in order["condition"]


def order_text(o):
    parts = [f"利確の指値 {money(o['limit_yen'])}円" if o["limit_yen"] is not None else "成行の売り"]
    if o["stop"]:
        parts.append(f"{money(o['stop_yen'])}円以下で成行" if o["stop_yen"] else "逆指値あり（値段は読めない）")
    if at_close(o):
        parts.append("引けで執行")
    return "／".join(parts) + f"、{o['ordered'] - o['filled']:g}株" + (f"、{short_day(o['expires'])}まで" if o["expires"] else "")


def sold_in_csv(orders, position):
    """Whether the CSV shows the whole position sold: the sale is then missing from the holdings file."""
    sold = sum(o["filled"] for o in orders if o["code"][:4] == position.code[:4] and o["side"] == "sell"
               and o["at"].date() >= position.bought_on)
    bought = sum(o["filled"] for o in orders if o["code"][:4] == position.code[:4] and o["side"] == "buy"
                 and o["at"].date() >= position.bought_on)
    return bought > 0 and sold >= bought


def card(position, today, sessions, orders, csv_day, due_shares=None):
    """One position: ``dict(name, due, number, last, next, facts)``; ``next`` is the action, ``facts`` what it rests on."""
    plan = position.plan or {}
    number, last = deadline(position, sessions, today)
    sells = live_sells(orders, position.code, today)
    # A closing limit may go unfilled. One order must not cover two lots of the same stock twice.
    needed = position.shares if due_shares is None else due_shares
    covered = sum(o["ordered"] - o["filled"] for o in sells
                  if (o.get("condition") or "").strip() in ("引成", "引成行", "引け成行")
                  and o["limit_yen"] is None and not o["stop"] and o["expires"] == last)
    closing = last is not None and covered == needed
    mismatch = not closing and any(at_close(o) for o in sells)
    closes = bool(plan.get("exit_close"))
    facts = []
    if csv_day is not None and sold_in_csv(orders, position):
        action = "CSVでは売却済み。画面で確かめ、売った値段をアプリに記録する"
    elif not plan:
        action = "売りの条件が未設定。利確・損切り・期限を決める"
    elif last is None and "max_sessions" in plan:
        action = "期限の日を確かめられない。買った日を1日目として数え、売り注文が有効かを画面で確かめる"
    elif last is not None and today > last:
        action = "**期限を過ぎています。** 次の寄付きで売る（売れていれば記録する）"
    elif last is not None and today == last and closes:
        action = "**今日が期限。** " + (
            "引けで売る注文がCSVにある。今も有効か、ほかの売り注文と重ならないかを画面で確かめる" if closing else
            "期限日の全株分の引成は未手配です。既存の引け注文を確認し、重複を避けて訂正する" if mismatch else
            "引けで売る注文（引成）が未手配。寄付き前に利確・損切りの注文を取り消して、引成の売りを出す"
            "（日中に注文を触れる日だけ、15:20ごろまでに切り替えてもよい）。引成に替えた後は、日中の損切りは効かない")
    elif last is not None and today == last:
        action = "**今日が期限。** 今日の終値の後、次の寄付きで売る注文を出す"
    else:
        action = "寄付き前に、利確と損切りの売り注文が今も有効か画面で確かめる。なければ置き直す"
    target, stop = limit_price(position), stop_price(position)
    brief = "売却の記録がまだ" if action.startswith("CSVでは") else "売りの条件が未設定" if not plan else \
        "期限の日が未確認" if last is None and "max_sessions" in plan else None
    if brief is None and last is not None and today is not None and today >= last:
        brief = f"**期限（{short_day(last)}）が来ています。** " + (
            "今日の寄付きで売る" if today > last else "終値の後、次の寄付きで売る注文を出す" if not closes
            else "引けの売り注文を確かめる" if closing else "**引けの売り注文が未手配**")
    off, terms = [], []
    if "target_pct" in plan:
        terms.append(f"利確 {money(target)}円（+{plan['target_pct']:g}%）" if target else f"利確 +{plan['target_pct']:g}%（終値で判定）")
    elif plan:
        terms.append("利確なし")
    if "stop_pct" in plan:
        terms.append(f"損切り {money(stop)}円（−{-plan['stop_pct']:g}%）" if stop else f"損切り −{-plan['stop_pct']:g}%（終値で判定）")
    if "max_sessions" in plan:
        terms.append(f"期限 {plan['max_sessions']}営業日目" + ("の引け" if closes else "の終値の後、次の寄付き"))
    if terms:
        facts.append(f"**計画（アプリの記録）** {'／'.join(terms)}")
    if csv_day is None:
        facts.append("**証券会社の注文** 注文CSVがなく、未確認")
    else:
        found = "・".join(order_text(o) for o in sells) or "出ている売り注文は見当たらない"
        facts.append(f"**証券会社の注文（{csv_day.month}/{csv_day.day}取得のCSV）** {found}。**今も有効かは未確認**")
        off = [f"利確（計画 {money(target)}円、注文 {money(o['limit_yen'])}円）" for o in sells
               if target and o["limit_yen"] is not None and not at_close(o) and abs(o["limit_yen"] / target - 1) > NEAR]
        off += [f"損切り（計画 {money(stop)}円、注文 {money(o['stop_yen'])}円）" for o in sells
                if stop and o["stop_yen"] and abs(o["stop_yen"] / stop - 1) > NEAR]
        if off:
            facts.append(f"**計画と注文が違う** {'・'.join(off)}。どちらにするか決めて、注文を訂正する")
        if closes and last is not None and today is not None and today < last:
            facts.append(f"**期限の引成** {'CSVにある' if closing else '未手配'}。{short_day(last)}の寄付き前に"
                         + ("有効か確かめる" if closing else "利確・損切りの注文から切り替える"))
    if closes and last is not None and mismatch:
        facts.append(f"**期限日の引成** 必要{needed:g}株のうちCSVで確認できた残数量は{covered:g}株。"
                     "執行日・注文種別と残数量を確認し、重複を避けて訂正する")
    if position.note:
        facts.append(f"**メモ** {position.note}")
    if brief is None:
        brief = (f"期限{short_day(last)}。" if last is not None else "") + "売り注文が有効か確かめる" + ("（**値段が計画と違う**）" if off else "")
    return dict(name=label(position.name, position.code), brief=brief, shares=position.shares, number=number, last=last, next=action,
                facts=facts, due=last is not None and today is not None and today >= last, closes=closes)


def cards(positions, today, sessions, orders, csv_day):
    open_positions = [p for p in positions if p.sold_on is None]
    due = Counter()
    for p in open_positions:
        if (p.plan or {}).get("exit_close"):
            due[p.code, deadline(p, sessions, today)[1]] += p.shares
    found = [card(p, today, sessions, orders, csv_day, due[p.code, deadline(p, sessions, today)[1]])
             for p in open_positions]
    return sorted(found, key=lambda c: (not c["due"], c["last"] or date.max, c["name"]))


def head(c, today):
    when = f"{short_day(today)}は{c['number']}営業日目" if c["number"] and today else "何営業日目かは未確認"
    last = f"期限 **{short_day(c['last'])}{'の引け' if c['closes'] else 'の終値の後'}**" if c["last"] else "期限の日は未確認"
    return f"**{c['name']}** {c['shares']:g}株・{when}・{last}"


def digest(found, gaps=()):
    """One line for the first screen of the phone."""
    items = [f"{c['name']}：{c['brief']}" for c in found]
    if gaps:
        items.append("**注文CSVと保有記録の照合が必要**")
    return "- **保有** " + ("　".join(items) or "個別株なし")


def lines(found, today, reached=()):
    """The page's section; ``reached`` are lines of the evening check about a sell price that was touched."""
    out = ["## 保有株：先にすること", ""]
    if not found and not reached:
        return out + ["保有中の個別株はありません。", ""]
    out += [f"- **確認** {r}" for r in reached] + ([""] if reached else [])
    for c in found:
        out += [head(c, today), "", f"- **次にすること** {c['next']}", *[f"- {f}" for f in c["facts"]], ""]
    return out


def tasks(found, today):
    """One plain line per position, for the morning's report."""
    return [f"{head(c, today)}：{c['next']}".replace("**", "") for c in found]


def notice(found):
    """The shortest form, for the notification."""
    return "・".join(f"{c['name']}は" + ("今日までに売る" if c["due"] else
                                      f"期限{short_day(c['last'])}" if c["last"] else "期限を確かめる") for c in found)
