"""Which of the day's candidates may rest as buy limits at the same time (2026-12-20, after an outside review).

The watchlist names candidates; this module cuts them to a set that keeps every limit of the user even when all of them
fill: stocks held (``max_names``), shares and yen per stock, the cash kept (``min_cash_pct``) and the number of orders
(``max_orders``). Cancelling the rest by hand after a few fills is not a way to keep a limit: the user cannot watch the
screen, and a market-wide fall fills several orders at once. Ordinary and deep limits share the same slots and cash.

What is known of the money comes from one record the user enters (``funds.json``): the broker's buying power, from which
the broker has already taken its resting buy orders, or the cash before that, with the number and yen of those orders.
It counts for one order day only: from the close before it. The order CSV adds the buys placed after the record. Without
a fresh record nothing is called orderable: the candidates and prices are shown for reference with what to check.
"""

from datetime import date, datetime, time
import json
from math import ceil
from pathlib import Path

from .files import publish
from .market import JAPAN

LOT = 100
CLOSE = time(15, 30)
BASES = dict(buying_power="買付余力（出ている買い注文を引いた後）", cash="現金（出ている買い注文を引く前）")


def load_funds(path):
    path = Path(path)
    if not path.exists():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    return check_funds(datetime.fromisoformat(saved["at"]), saved["yen"], saved["basis"], saved["open_buys"],
                       saved.get("open_buys_yen"))


def check_funds(at, yen, basis, open_buys, open_buys_yen=None):
    whole = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0
    if at.tzinfo is None:
        raise ValueError("確認した時刻にはタイムゾーンが必要です")
    if basis not in BASES or not whole(yen) or not whole(open_buys):
        raise ValueError("買付余力（または現金）と、出ている買い注文の件数を0以上の整数で入れてください")
    if open_buys and not (whole(open_buys_yen) and open_buys_yen > 0):
        raise ValueError("買い注文が出ているときは、その合計金額（--open-buys-yen）も入れてください")
    return dict(at=at, yen=yen, basis=basis, open_buys=open_buys, open_buys_yen=open_buys_yen or 0)


def save_funds(path, funds):
    publish(Path(path), json.dumps(dict(funds, at=funds["at"].isoformat()), ensure_ascii=False, indent=1) + "\n")


def stamp(at):
    return f"{at.month}/{at.day} {at:%H:%M}"


def live_buys(orders, target):
    """The buy orders of the CSV that may still fill on ``target``: waiting there, and not past their last day."""
    return [o for o in orders if o["side"] == "buy" and o["live"] and (o["expires"] is None or o["expires"] >= target)]


def order_yen(o):
    """The yen a resting buy may still take; None for a market order, whose price is unknown."""
    return None if o["limit_yen"] is None else round((o["ordered"] - o["filled"]) * o["limit_yen"])


def position_of_funds(funds, buys, day, target, now):
    """``(free yen after every resting buy, yen of those buys, their number, problem)`` for the order day ``target``."""
    counted = len({o["code"][:4] for o in buys})
    if funds is None:
        return None, None, counted, "買付余力の記録がありません"
    if target is None:
        return None, None, counted, "注文する日（次の取引日）を確かめられません"
    closed = datetime.combine(day, CLOSE, JAPAN.timezone)
    if not closed <= funds["at"] <= now or funds["at"].astimezone(JAPAN.timezone).date() > target:
        return None, None, counted, f"買付余力の記録が古い（{stamp(funds['at'])}）"
    later = [o for o in buys if o["at"].replace(tzinfo=JAPAN.timezone) > funds["at"]]
    if any(order_yen(o) is None for o in later):
        return None, None, funds["open_buys"] + len({o["code"][:4] for o in later}), "値段の分からない買い注文（成行）が出ています"
    extra = sum(order_yen(o) for o in later)
    reserved = funds["open_buys_yen"] + extra
    free = funds["yen"] - extra - (funds["open_buys_yen"] if funds["basis"] == "cash" else 0)
    return free, reserved, funds["open_buys"] + len({o["code"][:4] for o in later}), None


def make(offers, rules, held, buys, funds, day, target, now, max_fills=None, other_problems=()):
    """The orders that may rest together, in the order of ``offers`` (dicts with ``code``, ``name``, ``limit``, ``stop``).

    ``held`` are ``(code, value in yen or None)`` of the stocks held, ``buys`` the live buy orders of the CSV,
    ``max_fills`` a lower limit for the day (the morning after a US crash). A stock that breaks its own limit is passed
    over and the next one is tried. With a ``problem`` the result only says what the slots would allow."""
    names = {c[:4] for c, _ in held}
    free, reserved, resting, problem = position_of_funds(funds, buys, day, target, now)
    values = [v for _, v in held]
    if problem is None and None in values:
        problem = "評価額の分からない保有があります"
    problems = [p for p in (problem, *other_problems) if p]
    room = {"保有の枠がない": rules["max_names"] - len(names) - resting}
    if rules.get("max_orders"):
        room["同時に出す注文の上限"] = rules["max_orders"] - resting
    if max_fills is not None:
        room["米国急落の朝の上限"] = max_fills - resting
    full = min(room, key=room.get)
    slots = max(room[full], 0)
    keep = (rules.get("min_cash_pct") or 0) / 100
    account = None if problem else free + reserved + sum(values)
    waiting = {o["code"][:4] for o in buys}
    chosen, passed, total = [], [], 0
    for offer in offers:
        cost = round(offer["limit"] * LOT)
        why = ("保有中" if offer["code"][:4] in names else "もう買い注文が出ている" if offer["code"][:4] in waiting
               else f"1銘柄の株数の上限（{rules['max_shares']}株）" if rules["max_shares"] < LOT
               else "1銘柄の金額の上限" if rules.get("max_yen") and cost > rules["max_yen"]
               else full if len(chosen) >= slots
               else "買付余力が足りない" if problem is None and cost > free - total
               else f"約定後の現金が{rules['min_cash_pct']:g}%を割る" if problem is None and free - total - cost < keep * account
               else None)
        if why:
            passed.append(dict(offer, why=why))
            continue
        total += cost
        chosen.append(dict(offer, yen=cost, loss=round((offer["limit"] - offer["stop"]) * LOT)))
    needs = []
    if problem and None not in values:
        # The buying power that keeps the cash share after the first 1, 2, ... orders fill; the resting buys of the CSV
        # stay part of the account, as the broker has already taken them from the buying power.
        stocks, spent = sum(values) + sum(order_yen(o) or 0 for o in buys), 0
        for o in chosen:
            spent += o["yen"]
            needs.append(ceil((spent + keep * stocks) / (1 - keep) / 1000) * 1000)
    return dict(orders=chosen, passed=passed, problems=problems, slots=slots, held=len(names), resting=resting,
                max_names=rules["max_names"], yen=total, loss=sum(o["loss"] for o in chosen), needs=needs,
                names_after=len(names) + resting + len(chosen), keep_pct=rules.get("min_cash_pct") or 0,
                cash_after=None if problem else free - total, funds_at=None if problem else funds["at"],
                cash_after_pct=None if problem or not account else 100 * (free - total) / account,
                status="empty" if not offers else "full" if not slots else "unconfirmed" if problems
                else "ready" if chosen else "short")


def man(v):
    return f"{v / 10000:.1f}万円"


def money(v):
    return f"{v:,.0f}" if v == int(v) else f"{v:,.1f}"


def digest(plan, checks=()):
    """The first screen's lines: how many new orders at most and their burden, and what still holds them back."""
    n, burden = len(plan["orders"]), f"買付{plan['yen']:,}円・逆指値で概算損失{plan['loss']:,}円"
    todo = [*plan["problems"], *checks]
    new = {"empty": "0件（候補ゼロ）", "full": "0件（空き枠ゼロ）", "short": "0件（上限か現金で見送り）",
           "unconfirmed": f"**まだ出さない。** 発注可能額は未確認（枠だけなら最大{n}銘柄、{burden}）",
           "ready": f"{'**確認が済むまで出さない。** 最大' if checks else '**'}{n}銘柄{'' if checks else 'まで**'}（{burden}）"}[plan["status"]]
    whys = {}
    for p in plan["passed"]:
        whys[p["why"]] = whys.get(p["why"], 0) + 1
    return [f"- **新しい買い** {new}"] \
        + ([f"- **待つ理由** {'。'.join(t.split('（')[0] for t in todo)}"] if todo and n else []) \
        + ([f"- **見送り** {'、'.join(f'{why} {k}銘柄' for why, k in whys.items())}"] if whys else [])


HEADS = dict(
    empty="**今日の新しい買い注文はありません（候補ゼロ）。** 現状維持で問題ありません。",
    full="**今日の新しい買い注文はありません（空き枠ゼロ）。** 保有と、出ている買い注文で上限に達しています。",
    short="**今日の新しい買い注文はありません（上限か現金で見送り）。** 現状維持で問題ありません。",
    unconfirmed="**発注可能額は未確認です。下はまだ注文しません。**")


def lines(plan, target, new_deadline, checks=()):
    """The page's section. ``checks`` are the things still to confirm besides the plan's own problems."""
    out = [f"## 今日の注文案（{target}）", ""]
    ready = plan["status"] == "ready"
    if ready and checks:
        out.append(f"**確認が残っています。済むまで注文しません**（済めば{len(plan['orders'])}銘柄を同時に出せます）。")
    elif ready:
        out.append(f"**今日出せる新しい買い注文：{len(plan['orders'])}銘柄。** 全部約定しても決めた上限に収まります。")
    else:
        out.append(HEADS[plan["status"]])
    out.append("")
    todo = [*plan["problems"], *checks] if plan["orders"] or plan["problems"] else list(checks)
    if todo and plan["status"] != "empty":
        out += [f"- **確認** {t}" for t in todo]
        if plan["problems"]:
            out.append("- **確認の方法** 証券会社の画面で「買付余力」と「出ている買い注文」を見る")
        out.append("")
    if plan["orders"]:
        if plan["problems"]:
            out += [f"**参考：枠だけで絞った{len(plan['orders'])}銘柄**（順位の高い順、各{LOT}株）", ""]
        for n, o in enumerate(plan["orders"], 1):
            sell = "／".join(([f"利確 {money(o['target'])}円"] if o.get("target") else []) + [f"逆指値 {money(o['stop'])}円", o["until"]])
            out.append(f"{n}. **{o['name']}** 買い **{money(o['limit'])}円**{o.get('kind', '')} → {sell}"
                       f"（買付 {o['yen']:,}円・概算損失 {o['loss']:,}円）")
        cash = "未確認" if plan["cash_after"] is None else f"{plan['cash_after']:,}円（{plan['cash_after_pct']:.0f}%）"
        resting = f"＋注文中{plan['resting']}" if plan["resting"] else ""
        out += ["", f"- **全部約定したら** 追加の買付 **{plan['yen']:,}円**、保有 {plan['names_after']}銘柄"
                    f"（今{plan['held']}{resting}＋新規{len(plan['orders'])}、上限{plan['max_names']}）、残る現金 {cash}",
                f"- **逆指値での概算損失** 全件で **{plan['loss']:,}円**。最大損失ではなく、急落や翌朝の値飛びではこれより大きくなります",
                f"- **今日買えた株の期限** {new_deadline}（保有中の株の期限とは別）"]
        if plan["needs"]:
            out.append(f"- **必要な買付余力の目安**（現金{plan['keep_pct']:g}%を残す）"
                       + "、".join(f"{n}銘柄 {man(v)}" for n, v in enumerate(plan["needs"], 1)) + "以上")
        out.append("- すでに出した買い注文があれば、その分を減らします。同じ銘柄に重ねて出しません")
    if plan["passed"]:
        groups = {}
        for p in plan["passed"]:
            groups.setdefault(p["why"], []).append(p["name"])
        out += ["", "- **見送る候補** " + "。".join(f"{'・'.join(v)}＝{why}" for why, v in groups.items())]
    return out + [""]
