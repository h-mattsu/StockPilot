"""The user's watchlist: stocks to buy only when a condition written in advance is met on the close.

The file is personal and lives next to the holdings (``data/holdings/watchlist.json``, not in git). Each entry says
why the stock is watched, what would end the watch, the buy conditions (all must hold on the same close), a last
day, and the swing exit plan to use if it is bought. The daily holdings check reads it and reports, per entry,
which conditions the close meets, whether a holding slot is free (at most ``max_names`` stocks held), and a share
count from the loss the user accepts at the stop. It only reports: it never trades and never changes the file.

None of the conditions are validated (the swing setups and the regime rule were not adopted); they are the user's
own and exist so that a purchase is decided before the day, not on it.
"""

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from math import floor
from pathlib import Path

from .names import label

# ``auto_fill`` False: no automatic entry fills the list (the user, 2026-12-26), also when one of the user's ends.
DEFAULT_RULES = dict(max_names=None, max_entries=10, max_shares=100, max_yen=None, min_cash_pct=None, max_orders=None,
                     auto_fill=True)
BUY_KEYS = ("at_or_below", "at_or_above", "above_sma", "below_sma", "not_before")
CANCEL_KEYS = ("below", "until")
PLAN_KEYS = ("target_pct", "stop_pct", "max_sessions")
NOTE = ("監視リストの買う条件は利用者が前もって決めたもので、検証していない（スイングの型・地合いの条件は過去検証で不採用）。"
        "条件は引けの値で判定し、買うなら翌営業日に指値で買う（寄付きの成行では買わない）。保有が上限の銘柄数に達している間は、条件を満たしても買わない")


def code5(code):
    code = str(code).strip().upper()
    return code if len(code) == 5 else f"{code}0"


def positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def check_terms(code, buy, cancel, plan, max_loss_yen):
    """Raise when an entry cannot be checked; return the cleaned buy, cancel and plan."""
    buy = {k: v for k, v in (buy or {}).items() if v is not None}
    cancel = {k: v for k, v in (cancel or {}).items() if v is not None}
    plan = {k: v for k, v in (plan or {}).items() if v is not None}
    if set(buy) - set(BUY_KEYS) or set(cancel) - set(CANCEL_KEYS) or set(plan) - set(PLAN_KEYS) - {"set_on", "target_limit", "stop_order", "exit_close", "through_earnings"}:
        raise ValueError(f"{code}: 未知の条件があります")
    if not set(buy) - {"not_before"}:
        raise ValueError(f"{code}: 買う条件（価格か移動平均）を1つ以上決めてください")
    for key in ("at_or_below", "at_or_above"):
        if key in buy and not positive(buy[key]):
            raise ValueError(f"{code}: {key} は正の価格にしてください")
    for key in ("above_sma", "below_sma"):
        if key in buy and not (isinstance(buy[key], int) and not isinstance(buy[key], bool) and buy[key] > 1):
            raise ValueError(f"{code}: {key} は2以上の営業日数にしてください")
    if "below" in cancel and not positive(cancel["below"]):
        raise ValueError(f"{code}: 監視をやめる価格は正の数にしてください")
    if "until" not in cancel:
        raise ValueError(f"{code}: 監視の期限（until）を決めてください")
    # The take-profit may be left out on purpose (sell at the stop or the deadline only); stop and deadline are required.
    if not (("target_pct" not in plan or positive(plan["target_pct"])) and isinstance(plan.get("stop_pct"), (int, float))
            and plan["stop_pct"] < 0 and isinstance(plan.get("max_sessions"), int) and plan["max_sessions"] > 0):
        raise ValueError(f"{code}: 買った後の売りの条件（利益確定・損切り・期限）を決めてください")
    if "target_limit" in plan and not (plan["target_limit"] is True and "target_pct" in plan):
        raise ValueError(f"{code}: 指値の利益確定は利益確定（target_pct）と一緒に決めてください")
    if "through_earnings" in plan and plan["through_earnings"] is not True:
        raise ValueError(f"{code}: 決算をまたぐ前提（through_earnings）は true にしてください")
    if max_loss_yen is not None and not positive(max_loss_yen):
        raise ValueError(f"{code}: 損切りで受け入れる損失額は正の数にしてください")
    return buy, cancel, plan


@dataclass
class Entry:
    code: str
    added_on: date
    buy: dict
    cancel: dict
    plan: dict
    name: str | None = None
    reasons: list = field(default_factory=list)
    breaks: list = field(default_factory=list)
    max_loss_yen: int | None = None
    note: str | None = None
    removed_on: date | None = None
    removed_reason: str | None = None

    @classmethod
    def from_json(cls, row):
        code = code5(row["code"])
        buy = dict(row.get("buy") or {})
        cancel = dict(row.get("cancel") or {})
        for key in ("not_before",):
            if key in buy:
                buy[key] = date.fromisoformat(buy[key])
        if "until" in cancel:
            cancel["until"] = date.fromisoformat(cancel["until"])
        buy, cancel, plan = check_terms(code, buy, cancel, row.get("plan"), row.get("max_loss_yen"))
        day = lambda v: None if v in (None, "") else date.fromisoformat(v)
        return cls(code, date.fromisoformat(row["added_on"]), buy, cancel, plan, row.get("name"),
                   list(row.get("reasons", [])), list(row.get("breaks", [])), row.get("max_loss_yen"),
                   row.get("note"), day(row.get("removed_on")), row.get("removed_reason"))

    def to_json(self):
        text = lambda v: None if v is None else str(v)
        return dict(code=self.code, name=self.name, added_on=str(self.added_on), reasons=self.reasons,
                    breaks=self.breaks, buy={k: text(v) if isinstance(v, date) else v for k, v in self.buy.items()},
                    cancel={k: text(v) if isinstance(v, date) else v for k, v in self.cancel.items()},
                    plan=self.plan, max_loss_yen=self.max_loss_yen, note=self.note,
                    removed_on=text(self.removed_on), removed_reason=self.removed_reason)


def load(path):
    path = Path(path)
    if not path.exists():
        return dict(DEFAULT_RULES), []
    saved = json.loads(path.read_text(encoding="utf-8"))
    rules = dict(DEFAULT_RULES, **saved.get("rules", {}))
    if rules["max_names"] is not None and not (isinstance(rules["max_names"], int) and rules["max_names"] > 0):
        raise ValueError("rules: max_names（保有の銘柄数の上限）は正の整数か null にしてください")
    if rules["max_shares"] is not None and not (isinstance(rules["max_shares"], int) and rules["max_shares"] > 0):
        raise ValueError("rules: max_shares は正の整数か null にしてください")
    if rules["max_yen"] is not None and not positive(rules["max_yen"]):
        raise ValueError("rules: max_yen（1銘柄の金額の上限）は正の数か null にしてください")
    if rules["min_cash_pct"] is not None and not (positive(rules["min_cash_pct"]) and rules["min_cash_pct"] < 100):
        raise ValueError("rules: min_cash_pct（残す現金の割合）は 0〜100 の数か null にしてください")
    if not isinstance(rules["auto_fill"], bool):
        raise ValueError("auto_fill は true か false にしてください")
    orders = rules["max_orders"]
    if orders is not None and not (type(orders) is int and orders > 0):
        raise ValueError("rules: max_orders（同時に置く買い注文の上限）は正の整数か null にしてください")
    return rules, [Entry.from_json(row) for row in saved.get("entries", [])]


def save(path, rules, entries):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = dict(rules=rules, entries=[e.to_json() for e in entries])
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    temp.replace(path)


def add(rules, entries, entry):
    active = [e for e in entries if e.removed_on is None]
    if any(e.code == entry.code for e in active):
        raise ValueError(f"{entry.code} はすでに監視中です（やめるなら watchlist remove）")
    if len(active) >= rules["max_entries"]:
        raise ValueError(f"監視は {rules['max_entries']} 銘柄までです。先にどれかをやめてください")
    return [*entries, entry]


def remove(entries, code, day, reason):
    active = [e for e in entries if e.code == code and e.removed_on is None]
    if not active:
        raise ValueError(f"{code} は監視中ではありません")
    active[0].removed_on, active[0].removed_reason = day, reason
    return entries


def closes(source, code, day, sessions=80):
    """Raw and split-adjusted closes up to ``day``, oldest first, from the code's daily bars."""
    rows = source.records("/equities/bars/daily", {"code": code, "from": str(day - timedelta(days=sessions * 2)),
                                                   "to": str(day)})
    out = [(date.fromisoformat(r["Date"][:10]), float(r["C"]), float(r["AdjC"])) for r in rows
           if r.get("C") is not None and r.get("AdjC") is not None and r["Date"][:10] <= str(day)]
    return sorted(out)


def weekdays_between(start, end):
    return sum(1 for k in range(1, (end - start).days + 1) if (start + timedelta(days=k)).weekday() < 5)


def evaluate(entry, day, bars, slots_free, held_codes, earnings=None, news=(), max_shares=None, max_yen=None):
    """One entry's row: each buy condition on the close of ``day``, the stop to end the watch, and the size."""
    from .earnings_dates import plan_flags

    row = dict(code=entry.code, name=entry.name, added_on=str(entry.added_on), reasons=entry.reasons,
               breaks=entry.breaks, plan=entry.plan, conditions=[], cancel=[], disclosures=list(news))
    if not bars or bars[-1][0] != day:
        row.update(close=None, status="price_missing")
        return row
    close, adjusted = bars[-1][1], [b[2] for b in bars]
    row["close"] = close
    row["change_20_pct"] = round(100 * (adjusted[-1] / adjusted[-21] - 1), 2) if len(adjusted) > 20 else None
    conditions = []
    for key, value in entry.buy.items():
        if key == "at_or_below":
            conditions.append(dict(key=key, label=f"終値 {yen(value)}円以下", met=close <= value))
        elif key == "at_or_above":
            conditions.append(dict(key=key, label=f"終値 {yen(value)}円以上", met=close >= value))
        elif key in ("above_sma", "below_sma"):
            if len(adjusted) < value:
                conditions.append(dict(key=key, label=f"{value}日平均", met=None))
                continue
            average = sum(adjusted[-value:]) / value
            # The average is on the adjusted basis; show it in today's yen.
            level = round(average * close / adjusted[-1], 1)
            above = key == "above_sma"
            conditions.append(dict(key=key, label=f"終値が{value}日平均（{yen(level)}円）より{'上' if above else '下'}",
                                   level=level, met=adjusted[-1] > average if above else adjusted[-1] < average))
        elif key == "not_before":
            conditions.append(dict(key=key, label=f"{value} 以降", met=day >= value))
    row["conditions"] = conditions
    if "below" in entry.cancel and close < entry.cancel["below"]:
        row["cancel"].append(f"終値が {yen(entry.cancel['below'])}円を下回った")
    if day > entry.cancel["until"]:
        row["cancel"].append(f"監視の期限 {entry.cancel['until']} を過ぎた")
    estimate = (earnings or {}).get("estimated_date")
    if estimate is not None:
        row["next_earnings"] = str(estimate)
        # Bought at the next open and held for max_sessions: would the results come out while held?
        row.update(plan_flags(earnings, day, entry.plan))
        row["earnings_announced"] = earnings.get("basis") == "announced"
    stop = abs(entry.plan["stop_pct"]) / 100
    # Shares: the loss the user accepts at the stop, capped at ``max_shares`` per stock; the cap alone when no loss
    # is set. ``max_yen`` does not cut the count (the user buys whole units): it marks a stock whose shares cost more.
    by_loss = floor(entry.max_loss_yen / (close * stop)) if entry.max_loss_yen else None
    shares = min((n for n in (by_loss, max_shares) if n is not None), default=None)
    if shares is not None:
        row["size"] = dict(shares=shares, yen=round(shares * close), loss_at_stop_yen=round(shares * close * stop),
                           capped=max_shares is not None and (by_loss is None or by_loss > max_shares))
        if max_yen:
            row["size"]["over_yen"] = shares * close > max_yen
    met = [c["met"] for c in conditions]
    if row["cancel"]:
        row["status"] = "cancel"
    elif entry.code in held_codes:
        row["status"] = "held"
    elif None in met:
        row["status"] = "data_short"
    elif all(met):
        row["status"] = "buy" if slots_free is None or slots_free > 0 else "buy_no_slot"
    else:
        row["status"] = "wait"
    return row


def report(source, path, day, held_codes, earnings_for=None, news_for=None):
    """The watchlist section of the holdings check, and what could not be read."""
    rules, entries = load(path)
    active = [e for e in entries if e.removed_on is None and e.added_on <= day]
    slots_free = None if rules["max_names"] is None else rules["max_names"] - len(held_codes)
    rows, missing = [], []
    for entry in active:
        try:
            bars = closes(source, entry.code, day)
        except Exception as err:  # noqa: BLE001 - one stock's prices should not stop the others
            bars = []
            missing.append(f"監視 {entry.code} 株価: {err}")
        earnings = None
        if earnings_for is not None:
            try:
                earnings = earnings_for(entry.code)
            except Exception as err:  # noqa: BLE001 - an estimate is optional
                missing.append(f"監視 {entry.code} 決算日の推定: {err}")
        rows.append(evaluate(entry, day, bars, slots_free, held_codes, earnings,
                             (news_for or (lambda code: []))(entry.code), rules["max_shares"], rules["max_yen"]))
    return dict(rules=rules, held_names=len(held_codes), slots_free=slots_free, entries=rows, note=NOTE), missing


STATUS = dict(buy="終値の条件を満たした（指値の候補。出す注文は監視リストのページの「今日のまとめ」だけ）",
              buy_no_slot="終値の条件を満たしたが、保有の枠が空いていないので買わない",
              wait="待つ", cancel="監視をやめる条件に該当（watchlist remove で外す）", held="保有中",
              data_short="平均を出す日数が足りない", price_missing="株価なし")


def yen(value):
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def lines(section):
    cap = section["rules"].get("max_names")
    out = [f"## 監視リスト（保有 {section['held_names']}銘柄／上限なし）" if cap is None else
           f"## 監視リスト（保有 {section['held_names']}銘柄／上限 {cap}、空き {max(section['slots_free'], 0)}）"]
    if not section["entries"]:
        return out + ["- 監視中の銘柄はありません"]
    for row in section["entries"]:
        marks = "・".join(f"{c['label']} {'○' if c['met'] else '×' if c['met'] is False else '？'}"
                          for c in row["conditions"])
        head = f"- {label(row['name'], row['code'])}：終値 {yen(row['close'])}円" if row.get("close") is not None \
            else f"- {label(row['name'], row['code'])}"
        if row.get("change_20_pct") is not None:
            head += f"（20日 {row['change_20_pct']:+}%）"
        out.append(f"{head} → {STATUS[row['status']]}")
        if marks:
            out.append(f"  - 買う条件：{marks}")
        if row["breaks"]:
            first = "買う前に必ず確かめる。" if row["status"] == "buy" else ""
            out.append(f"  - やめる理由：{'・'.join(row['breaks'])}（{first}自動では判定しない）")
        for reason in row["cancel"]:
            out.append(f"  - {reason}")
        extra = []
        if row.get("size"):
            s = row["size"]
            cap = f"、上限{section['rules']['max_shares']}株" if s.get("capped") else ""
            extra.append(f"買うなら {s['shares']}株{cap}・約{s['yen']:,}円（損切りで約{s['loss_at_stop_yen']:,}円の損失）")
            if s.get("over_yen"):
                extra.append(f"1銘柄の上限（約{yen(section['rules']['max_yen'])}円）を超えるので買わない")
        plan = row["plan"]
        from .daily_picks import plan_text
        extra.append(f"買った後 {plan_text(plan)}")
        if row.get("next_earnings"):
            extra.append(f"次の決算 {row['next_earnings']}{'（会社発表）' if row.get('earnings_announced') else 'ごろ'}" + ("（保有期間中に来る）" if row.get("earnings_in_plan") else "")
                         + ("（保有期間中に来る・またぐ前提）" if row.get("earnings_through") else ""))
        out.append(f"  - {'、'.join(extra)}")
        for news in row["disclosures"]:
            out.append(f"  - {news['published_at'][:16]} {news['title']} {news['original_url']}")
    return out + ["", f"注：{section['note']}"]
