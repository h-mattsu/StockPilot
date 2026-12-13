"""The whole brokerage account once a month: its return, the same money kept in the ETF (1306), and the worst drop.

The user enters the account total (stocks and cash at the day's close) and the cash on a day near each month end, and
every deposit or withdrawal. The file is personal and lives under ``data/`` (not in git).

- The period return uses the modified Dietz method: deposits count from their day, so new money is not a gain.
- The ETF account starts with the first total in 1306 at that day's close; each deposit buys 1306 and each withdrawal
  sells it at the close of the first session on or after its day, and distributions are kept as cash. Fees and taxes
  are left out. The difference in yen is what the stock picking and the timing of cash added or cost.
- The worst drop is the largest fall of the chained period returns from their previous high, so it is measured on
  month-end totals and misses a drop that recovered within the month.
"""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import etf

GOAL_PCT = 1.5  # the lower end of the monthly return the user hopes for; a count of months, never a verdict
MONTH_DAYS = (25, 38)  # a period between records this long counts as a month
GOAL_NOTE = ("月ごとの成績は数銘柄の値動きで大きくぶれる。数か月〜1年の月次成績では方法の良し悪しを決められない"
             "（方法は plan-test で見る）。口座全体の月の収益と、ETF に置いた場合との差を記録するためのもの")


@dataclass(frozen=True)
class Entry:
    day: date
    total_yen: Decimal
    cash_yen: Decimal


@dataclass(frozen=True)
class Flow:
    day: date
    yen: Decimal  # deposit > 0, withdrawal < 0
    note: str | None = None


def amount(value, name):
    try:
        out = Decimal(str(value))
    except Exception as err:  # noqa: BLE001 - any unreadable number is the same input error
        raise ValueError(f"{name} は数にしてください") from err
    if not out.is_finite():
        raise ValueError(f"{name} は数にしてください")
    return out


def check_entry(entry):
    if entry.total_yen <= 0:
        raise ValueError(f"{entry.day}: 口座の総額は正の数にしてください")
    if not 0 <= entry.cash_yen <= entry.total_yen:
        raise ValueError(f"{entry.day}: 現金は 0 以上、総額以下にしてください")
    return entry


def load(path):
    path = Path(path)
    if not path.exists():
        return [], []
    saved = json.loads(path.read_text(encoding="utf-8"))
    entries = [check_entry(Entry(date.fromisoformat(r["date"]), amount(r["total_yen"], "総額"), amount(r["cash_yen"], "現金")))
               for r in saved.get("entries", [])]
    flows = [Flow(date.fromisoformat(r["date"]), amount(r["yen"], "入出金"), r.get("note"))
             for r in saved.get("flows", [])]
    if len({e.day for e in entries}) != len(entries):
        raise ValueError("同じ日の口座の記録が2つあります")
    return sorted(entries, key=lambda e: e.day), sorted(flows, key=lambda f: f.day)


def save(path, entries, flows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = dict(entries=[dict(date=str(e.day), total_yen=str(e.total_yen), cash_yen=str(e.cash_yen)) for e in entries],
                flows=[dict(date=str(f.day), yen=str(f.yen), note=f.note) for f in flows])
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    temp.replace(path)


def record(entries, entry):
    """Add a month's total; a later correction of the same day replaces it."""
    check_entry(entry)
    return sorted([e for e in entries if e.day != entry.day] + [entry], key=lambda e: e.day)


def add_flow(flows, flow):
    if flow.yen == 0:
        raise ValueError("入出金の額は 0 以外にしてください（入金は正、出金は負）")
    return sorted([*flows, flow], key=lambda f: f.day)


def last_session(sessions, day):
    before = [s for s in sessions if s <= day]
    return before[-1] if before else None


def first_session(sessions, day):
    after = [s for s in sessions if s >= day]
    return after[0] if after else None


def r2(value):
    return None if value is None else round(value, 2)


def dietz(start, end, flows, first, last):
    """Return in % over (first, last] with ``flows`` as (day, yen) weighted by the part of the period left."""
    days = (last - first).days
    weighted = sum(float(y) * (last - d).days / days for d, y in flows) if days else 0.0
    base = float(start) + weighted
    gain = float(end) - float(start) - sum(float(y) for _, y in flows)
    return None if base <= 0 else 100 * gain / base


def report(entries, flows, sessions, etf_close, distributions=None):
    """Per period: the account return and gain, the ETF account's return and value, and the running worst drop.

    ``sessions`` are the trading days from before the first entry, ``etf_close(day)`` the 1306 adjusted close on a
    session. A total recorded on a holiday is valued at the previous session's close. A deposit or withdrawal is
    traded at the close of the first session on or after its day; until then it is cash in the ETF account, so money
    deposited on a weekend never buys at the Friday close.
    """
    if not entries:
        return dict(periods=[], note=GOAL_NOTE, missing=["口座の記録がありません（stockpilot account record）"])
    missing = []
    events = etf.ex_dates(distributions if distributions is not None else etf.load_distributions(), sessions)
    priced_on = lambda d: last_session(sessions, d)
    start = entries[0]
    day0 = priced_on(start.day)
    if day0 is None:
        return dict(periods=[], note=GOAL_NOTE, missing=[f"{start.day} 以前の取引日がない（カレンダーが足りない）"])
    units, cash, held_from, queued = float(start.total_yen) / float(etf_close(day0)), 0.0, day0, []
    periods, index, etf_index, peak, worst = [], 1.0, 1.0, 1.0, 0.0
    ignored = [f for f in flows if f.day <= start.day]
    if ignored:
        missing.append(f"最初の記録（{start.day}）以前の入出金 {len(ignored)}件は最初の総額に含まれるとして数えない")
    for before, after in zip(entries, entries[1:]):
        inside = [f for f in flows if before.day < f.day <= after.day]
        end_session = priced_on(after.day)
        etf_start = units * float(etf_close(priced_on(before.day))) + cash
        for f in inside:
            cash += float(f.yen)
            queued.append((first_session(sessions, f.day), float(f.yen), f.day))
        due = sorted((q for q in queued if q[0] is not None and q[0] <= end_session), key=lambda q: q[0])
        queued = [q for q in queued if q not in due]
        for on, money, day in due:
            cash += float(etf.paid_between(events, held_from, on)) * units
            held_from = on
            price = float(etf_close(on))
            if money > 0:  # the deposit, waiting as cash, buys the ETF
                units += money / price
                cash -= money
            elif cash < 0:  # the withdrawal left ``cash`` when it was made: sell only what the cash does not cover
                units += cash / price
                cash = 0.0
            if units < -1e-9:
                raise ValueError(f"{day}: 出金が ETF の口座の残高を超えます")
            units = max(units, 0.0)
        cash += float(etf.paid_between(events, held_from, end_session)) * units
        held_from = end_session
        etf_end = units * float(etf_close(end_session)) + cash
        moved = [(f.day, f.yen) for f in inside]
        ret = dietz(before.total_yen, after.total_yen, moved, before.day, after.day)
        etf_ret = dietz(etf_start, etf_end, moved, before.day, after.day)
        if ret is not None:
            index *= 1 + ret / 100
            peak = max(peak, index)
            worst = min(worst, index / peak - 1)
        if etf_ret is not None:
            etf_index *= 1 + etf_ret / 100
        days = (after.day - before.day).days
        monthly = MONTH_DAYS[0] <= days <= MONTH_DAYS[1]
        if not monthly:
            missing.append(f"{before.day}→{after.day} は {days}日で1か月とみなせないため、月の平均と目標の数に入れない")
        flows_yen = int(sum(y for _, y in moved))
        periods.append(dict(start=str(before.day), end=str(after.day), days=days, monthly=monthly,
                            total_yen=int(after.total_yen), cash_yen=int(after.cash_yen),
                            cash_share_pct=round(100 * float(after.cash_yen / after.total_yen), 1), flows_yen=flows_yen,
                            gain_yen=int(after.total_yen - before.total_yen) - flows_yen, return_pct=r2(ret),
                            etf_gain_yen=round(etf_end - etf_start - flows_yen), etf_return_pct=r2(etf_ret),
                            excess_pt=None if ret is None or etf_ret is None else round(ret - etf_ret, 2),
                            raw=(ret, etf_ret),
                            etf_account_yen=round(etf_end), difference_yen=round(float(after.total_yen) - etf_end),
                            drawdown_pct=round(100 * (index / peak - 1), 2)))
    last = entries[-1]
    pending = [f for f in flows if f.day > last.day]
    if pending:
        missing.append(f"最後の記録（{last.day}）より後の入出金 {len(pending)}件は次の記録から数える")
    if queued:
        missing.append(f"ETF の口座では、{len(queued)}件の入出金が次の取引日まで現金のまま")
    # Counts and averages use the unrounded returns, so +1.496% is not a month at +1.5%.
    months = [p.pop("raw") for p in periods if p["monthly"] and p["raw"][0] is not None]
    for p in periods:
        p.pop("raw", None)
    out = dict(since=str(start.day), until=str(last.day), periods=periods, note=GOAL_NOTE, missing=missing,
               goal_pct=GOAL_PCT, deposits_yen=int(sum(f.yen for f in flows if start.day < f.day <= last.day)))
    if periods:
        out.update(total_yen=int(last.total_yen), etf_account_yen=periods[-1]["etf_account_yen"],
                   difference_yen=periods[-1]["difference_yen"], cumulative_pct=round(100 * (index - 1), 2),
                   gain_yen=sum(p["gain_yen"] for p in periods), etf_gain_yen=sum(p["etf_gain_yen"] for p in periods),
                   etf_cumulative_pct=round(100 * (etf_index - 1), 2), worst_drawdown_pct=round(100 * worst, 2),
                   months=len(months),
                   mean_month_pct=round(sum(r for r, _ in months) / len(months), 2) if months else None,
                   months_up=sum(r > 0 for r, _ in months),
                   months_at_goal=sum(r >= GOAL_PCT for r, _ in months),
                   months_beat_etf=sum(e is not None and r > e for r, e in months))
    return out


def yen(value):
    return f"{value:+,}円"


def lines(result):
    out = ["# 口座全体の成績（月末の記録から）", ""]
    show = lambda v, unit="%": "—" if v is None else f"{v:+.2f}{unit}"
    if not result["periods"]:
        out.append("2回目の記録があると、月ごとの成績を出せます。")
    else:
        out += [f"- {result['since']} → {result['until']}：運用の損益 {yen(result['gain_yen'])}（入出金を除く）、"
                f"同じ入出金で ETF（1306）を持ち続けた場合 {yen(result['etf_gain_yen'])}",
                f"- 口座 {result['total_yen']:,}円、ETF の場合 {result['etf_account_yen']:,}円。差 {yen(result['difference_yen'])}",
                f"- 入出金を除いた増え方：口座 {result['cumulative_pct']:+.2f}%、ETF {result['etf_cumulative_pct']:+.2f}%。"
                f"月末の記録での最大の下落 {result['worst_drawdown_pct']:.2f}%"]
        if result["months"]:
            out.append(f"- 1か月の期間 {result['months']}回：月の平均 {show(result['mean_month_pct'])}、増えた月 "
                       f"{result['months_up']}回、ETF を上回った月 {result['months_beat_etf']}回、"
                       f"目標の下限（月 +{result['goal_pct']}%）に届いた月 {result['months_at_goal']}回")
        out += ["", "| 期間 | 日数 | 口座 | 現金の割合 | 入出金 | 運用の損益 | 口座の収益 | ETF | 差 | ピークからの下落 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for p in result["periods"]:
            out.append(f"| {p['start']}→{p['end']} | {p['days']} | {p['total_yen']:,}円 | {p['cash_share_pct']}% | "
                       f"{yen(p['flows_yen'])} | {yen(p['gain_yen'])} | {show(p['return_pct'])} | "
                       f"{show(p['etf_return_pct'])} | {show(p['excess_pt'], 'pt')} | {p['drawdown_pct']:.2f}% |")
    out += ["", f"注：{result['note']}。目標に届いた月の数は記録で、方法の判定には使わない。"
                "手数料・税は ETF 側に入れていない（口座の総額には含まれる）"]
    if result["missing"]:
        out += ["", *[f"- {m}" for m in result["missing"]]]
    return out
