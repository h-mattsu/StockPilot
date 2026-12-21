"""The user's real holdings: a once-a-day check of each position against rules fixed when it was bought.

The holdings file is personal and lives under ``data/`` (not in git). The check only reports: it never trades and
never changes the holdings. Each position is compared with TOPIX (1306) bought at the open of the same day.

Checks per open position
- return since the fill (split-adjusted; the open of the purchase day when the fill price is not known yet)
- the same period's TOPIX return and the difference
- price rules: close at or below ``review_pct`` asks for a review of the reasons, at or below ``sell_pct`` to sell
- sessions held and the next review milestone (20 and 60 sessions)
- the estimated next results date
- new TDnet disclosures of the company since the previous check, with topic tags
- the swing exit plan set when it was bought (``plan``): a profit target, a stop and a holding limit in sessions.
  The plan is the user's own and is not validated; the check only says when the close meets it.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from . import market_view
from .company_news import tdnet
from .files import publish
from .market import JAPAN
from .names import label

BENCHMARK = "13060"
PRICE_RULE_NOTE = ("「−20% で売る」は、過去検証の損切りの試験で効果を示せていない（60営業日まで持ち続けた場合より平均が"
                   "低く、−20% は売りを出す条件で損失の上限ではない。exit-rules-v1.1）。「−15% で見直す」は検証していない。"
                   "損失は、1銘柄と個別株の枠の比率、共通の下落要因、必要な現金で限る")
# First check of the user's picks (docs/analysis/real-holdings/protocol.md v3): this many purchases at 20 sessions.
VERDICT_MIN_POSITIONS, VERDICT_MIN_DATES, VERDICT_SESSIONS = 20, 10, 20
DEFAULT_RULES = dict(review_pct=-15, sell_pct=-20, milestones=[20, 60], earnings_warn_weekdays=5,
                     milestone_warn_sessions=2)
ALERT_TOPICS = ("risk", "guidance")
PLAN_KEYS = ("target_pct", "stop_pct", "max_sessions")
ORDER_FLAGS = ("target_limit", "stop_order", "exit_close")  # orders placed on the purchase day (plan_alerts)
PLAN_NOTE = ("売りの条件（利益確定・損切り・期限）は買うときに利用者が決めたもの。スクリーニングの上位20銘柄を "
             "+10%・−8%・20営業日で売る過去検証（2017〜2022年、plan-test-v1）では、同じ日の ETF との差は平均 +0.27pt で、"
             "偶然と区別できず不採用。条件は引けの値で判定し、売るなら翌営業日の寄付きになるため、損切りの損失は平均で約 −10% だった")


def code5(code):
    code = str(code).strip().upper()
    return code if len(code) == 5 else f"{code}0"


@dataclass
class Position:
    code: str
    shares: int
    bought_on: date
    price: Decimal | None = None  # fill price in yen; None until the user enters it
    name: str | None = None
    reasons: list = field(default_factory=list)
    breaks: list = field(default_factory=list)
    sold_on: date | None = None
    sold_price: Decimal | None = None
    note: str | None = None
    plan: dict = field(default_factory=dict)  # swing exit plan: target_pct > 0, stop_pct < 0, max_sessions > 0

    @classmethod
    def from_json(cls, row):
        num = lambda v: None if v in (None, "") else Decimal(str(v))
        day = lambda v: None if v in (None, "") else date.fromisoformat(v)
        shares = row["shares"]
        if not isinstance(shares, int) or isinstance(shares, bool) or shares <= 0:
            raise ValueError(f"{row.get('code')}: 株数は正の整数にしてください")
        price = num(row.get("price"))
        if price is not None and price <= 0:
            raise ValueError(f"{row.get('code')}: 約定価格は正の数にしてください")
        return cls(code5(row["code"]), shares, day(row["bought_on"]), price, row.get("name"),
                   list(row.get("reasons", [])), list(row.get("breaks", [])), day(row.get("sold_on")),
                   num(row.get("sold_price")), row.get("note"), check_plan(row.get("code"), row.get("plan")))

    def to_json(self):
        text = lambda v: None if v is None else str(v)
        return dict(code=self.code, name=self.name, shares=self.shares, bought_on=text(self.bought_on),
                    price=text(self.price), reasons=self.reasons, breaks=self.breaks,
                    sold_on=text(self.sold_on), sold_price=text(self.sold_price), note=self.note, plan=self.plan)


def open_positions(positions, code, bought_on=None):
    """The one open position of ``code`` that fill, sell or plan changes, as a one-item list.

    A code bought on more than one day is held as separate positions, each with its own plan and clock;
    ``bought_on`` picks one of them. Raises when the choice is not exactly one position."""
    matches = [p for p in positions if p.code == code and p.sold_on is None
               and (bought_on is None or p.bought_on == bought_on)]
    if len(matches) != 1:
        days = sorted({str(p.bought_on) for p in positions if p.code == code and p.sold_on is None})
        hint = f"（買付日 {'・'.join(days)}。--bought-on で選ぶ）" if len(days) > 1 or (days and bought_on) else ""
        raise ValueError(f"{code} の保有中のポジションが {len(matches)} 件あります{hint}")
    return matches


def check_plan(code, plan):
    """The exit plan with only the keys that are set; raises on a value that cannot be a plan."""
    plan = {k: v for k, v in (plan or {}).items() if v is not None}
    unknown = set(plan) - set(PLAN_KEYS) - {"set_on", *ORDER_FLAGS}
    if unknown:
        raise ValueError(f"{code}: 売りの条件に知らない項目があります: {sorted(unknown)}")
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if "target_pct" in plan and not (number(plan["target_pct"]) and plan["target_pct"] > 0):
        raise ValueError(f"{code}: 利益確定（target_pct）は正の数にしてください")
    if "target_limit" in plan and not (plan["target_limit"] is True and "target_pct" in plan):
        raise ValueError(f"{code}: 指値の利益確定（target_limit）は true で、利益確定（target_pct）と一緒に決めてください")
    for flag, needs in (("stop_order", "stop_pct"), ("exit_close", "max_sessions")):
        if flag in plan and not (plan[flag] is True and needs in plan):
            raise ValueError(f"{code}: {flag} は true で、{needs} と一緒に決めてください")
    if "stop_pct" in plan and not (number(plan["stop_pct"]) and plan["stop_pct"] < 0):
        raise ValueError(f"{code}: 損切り（stop_pct）は負の数にしてください")
    if "max_sessions" in plan and not (isinstance(plan["max_sessions"], int) and not isinstance(plan["max_sessions"], bool)
                                       and plan["max_sessions"] > 0):
        raise ValueError(f"{code}: 期限（max_sessions）は正の整数にしてください")
    return plan


def plan_alerts(plan, ret, held, warn, high_ret=None, low_ret=None):
    """Alerts for the swing exit plan; ``ret`` is the close's return in %, ``high_ret``/``low_ret`` the session's.

    By default every condition is judged on the close and sold at the next open. Orders placed on the purchase day
    change that: ``target_limit`` (a limit sell at the target: the high reaching it means it filled), ``stop_order``
    (a stop order at the stop: the low reaching it) and ``exit_close`` (the deadline is a sale at the close of the
    last session: the evening before, the user is told to place it).
    """
    if not set(plan) & set(PLAN_KEYS):
        return ["plan_missing"]
    alerts = []
    if plan.get("target_limit"):
        if high_ret is not None and high_ret >= plan["target_pct"]:
            alerts.append("plan_target_limit")
    elif ret is not None and "target_pct" in plan and ret >= plan["target_pct"]:
        alerts.append("plan_target")
    if plan.get("stop_order"):
        if low_ret is not None and low_ret <= plan["stop_pct"]:
            alerts.append("plan_stop_order")
    elif ret is not None and "stop_pct" in plan and ret <= plan["stop_pct"]:
        alerts.append("plan_stop")
    if plan.get("exit_close"):
        left = plan["max_sessions"] - held
        alerts += ["plan_time"] if left < 0 else ["plan_time_close"] if left == 0 else \
            ["plan_time_tomorrow"] if left == 1 else []
    elif "max_sessions" in plan:
        if held >= plan["max_sessions"]:
            alerts.append("plan_time")
        elif plan["max_sessions"] - held <= warn:
            alerts.append("plan_time_soon")
    return alerts


def load(path):
    saved = json.loads(Path(path).read_text(encoding="utf-8"))
    rules = dict(DEFAULT_RULES, **saved.get("rules", {}))
    if not rules["sell_pct"] <= rules["review_pct"] < 0:
        raise ValueError("rules: sell_pct <= review_pct < 0 にしてください")
    return rules, [Position.from_json(row) for row in saved.get("positions", [])]


def save(path, rules, positions):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = dict(rules=rules, positions=[p.to_json() for p in positions])
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    temp.replace(path)


def pct(now, before):
    return None if now is None or before is None or before <= 0 else round(float(now / before - 1) * 100, 2)


def entry_level(position, bought):
    """Split-adjusted entry on today's adjustment basis, and whether it is the user's fill or the day's open."""
    if bought is None:
        return None, None
    if position.price is not None:
        if not bought.close or not bought.adjusted_close:
            return None, None
        return position.price * bought.adjusted_close / bought.close, "fill"
    return bought.adjusted_open, "open_estimate"


def milestone(sessions_held, rules):
    ahead = [m for m in rules["milestones"] if m >= sessions_held]
    if not ahead:
        return None
    target = min(ahead)
    return dict(sessions=target, sessions_until=target - sessions_held,
                due=target - sessions_held <= rules["milestone_warn_sessions"])


def paid_per_share(events, bought_on, until):
    """Dividends per share for a holder bought at ``bought_on``'s open and held through ``until``."""
    return sum((amount for ex, amount in (events or {}).items() if bought_on < ex <= until), Decimal(0))


def cost_yen(position, bought):
    """Yen paid: the fill, or the purchase day's unadjusted open while the fill is not entered."""
    if position.price is not None:
        return float(position.price * position.shares)
    if bought is None or not bought.adjusted_open or not bought.close or not bought.adjusted_close:
        return None
    return float(bought.adjusted_open * bought.close / bought.adjusted_close * position.shares)


def with_income(row, position, bought, bench_bought, dividend, etf_paid):
    """Add dividends to the stock and distributions to the ETF, so both sides count their cash income."""
    cost = cost_yen(position, bought)
    income = float(dividend * position.shares)
    total = None if row["return_pct"] is None or not cost else round(row["return_pct"] + income / cost * 100, 2)
    bench = None
    if row["topix_pct"] is not None and bench_bought is not None and bench_bought.adjusted_open:
        bench = round(row["topix_pct"] + float(etf_paid / bench_bought.adjusted_open) * 100, 2)
    row.update(cost_yen=cost, dividend_yen=income, total_return_pct=total, topix_total_pct=bench,
               excess_total_pct=None if total is None or bench is None else round(total - bench, 2))
    return row


def evaluate(position, day, sessions, today, bought, bench_today, bench_bought, rules, earnings, news):
    """One position's row. ``sessions`` are the trading days up to ``day``."""
    alerts = []
    held = sum(1 for s in sessions if position.bought_on <= s <= day)
    entry, basis = entry_level(position, bought)
    now = today.adjusted_close if today else None
    ret = pct(now, entry)
    bench = pct(bench_today.adjusted_close if bench_today else None,
                bench_bought.adjusted_open if bench_bought else None)
    if ret is None:
        alerts.append("price_missing")
    elif ret <= rules["sell_pct"]:
        alerts.append("sell_rule")
    elif ret <= rules["review_pct"]:
        alerts.append("review_rule")
    high = pct(today.adjusted_high if today else None, entry)
    low = pct(today.adjusted_low if today else None, entry)
    alerts += plan_alerts(position.plan, ret, held, rules["milestone_warn_sessions"], high, low)
    step = milestone(held, rules)
    if step and step["due"]:
        alerts.append(f"milestone_{step['sessions']}")
    estimate = (earnings or {}).get("estimated_date")
    if estimate is not None:
        gap = sum(1 for k in range((estimate - day).days + 1)
                  if (day + timedelta(days=k)).weekday() < 5) - 1
        if 0 <= gap <= rules["earnings_warn_weekdays"]:
            alerts.append("earnings_soon")
    flagged = [n for n in news if set(n["topics"]) & set(ALERT_TOPICS)]
    if flagged:
        alerts.append("disclosure_to_read")
    elif news:
        alerts.append("new_disclosure")
    value = None if today is None or today.close is None else float(today.close * position.shares)
    return dict(code=position.code, name=position.name, shares=position.shares, bought_on=str(position.bought_on),
                entry_basis=basis, entry_adjusted=None if entry is None else round(float(entry), 2),
                close=None if today is None or today.close is None else float(today.close), value_yen=value,
                return_pct=ret, topix_pct=bench,
                excess_pct=None if ret is None or bench is None else round(ret - bench, 2),
                sessions_held=held, next_milestone=step,
                next_earnings=None if estimate is None else dict(estimated_date=str(estimate),
                                                                basis=earnings.get("basis")),
                disclosures=news, alerts=alerts, reasons=position.reasons, breaks=position.breaks,
                plan=position.plan or None, target_limit_yen=limit_price(position), stop_order_yen=stop_price(position),
                sessions_left=(position.plan["max_sessions"] - held) if "max_sessions" in position.plan else None)


def limit_price(position):
    """The take-profit limit sell price in yen (the fill times the target), when the plan places one."""
    plan = position.plan or {}
    if not plan.get("target_limit") or position.price is None:
        return None
    return round(float(position.price) * (1 + plan["target_pct"] / 100), 1)


def stop_price(position):
    """The stop order's trigger price in yen (the fill times the stop), when the plan places one."""
    plan = position.plan or {}
    if not plan.get("stop_order") or position.price is None:
        return None
    return round(float(position.price) * (1 + plan["stop_pct"] / 100), 1)


LABELS = dict(sell_rule="売りのルールに該当", review_rule="見直しのルールに該当", price_missing="株価なし",
              earnings_soon="決算発表が近い", disclosure_to_read="要確認の開示", new_disclosure="新しい開示",
              plan_target="利益確定の条件に到達", plan_target_limit="利益確定の指値に到達", plan_stop_order="損切りの逆指値に到達",
              plan_time_tomorrow="明日が期限の日", plan_time_close="今日が期限の日", plan_stop="損切りの条件に到達", plan_time="保有の期限に到達",
              plan_time_soon="保有の期限が近い", plan_missing="売りの条件が未設定（holdings plan で決める）")


def signed(value):
    return "—" if value is None else f"{value:+.2f}%"


ACTIONS = dict(plan_target="利益確定の条件に到達。次の寄付きで売る",
               plan_target_limit="高値が利益確定の指値に届いた。指値の売りが約定したか確かめ、holdings sell で記録する",
               plan_stop_order="安値が損切りの逆指値に届いた。逆指値の売りが約定したか確かめ、holdings sell で記録する",
               plan_time_tomorrow="明日が期限の日。明日の寄付き前に、利益確定・損切りの注文を取り消して、引けで売る注文（引け成行）を出す",
               plan_time_close="今日が期限の日。引けで売れたか確かめて記録する。売れていなければ次の寄付きで売る",
               plan_stop="損切りの条件に到達。次の寄付きで売る",
               plan_time="保有の期限に到達。次の寄付きで売る", sell_rule="売りのルール（−20%）に該当",
               price_missing="株価がなく、売りの条件を判定できない")


def action_lines(report, morning=False):
    """What the user has to act on: sale conditions met, and watchlist entries whose condition was met or to drop.

    ``morning``: before the next open. The deadlines are then told by ``held_today`` for that day ("tomorrow" of the
    evening is wrong by now), and the list may have been filled anew since the check, so its stocks are not named."""
    out, automatic = [], []
    for row in report["positions"]:
        hit = [a for a in row["alerts"] if a in ACTIONS and not (morning and a.startswith("plan_time"))]
        if hit:
            change = "" if row["return_pct"] is None else f"（{signed(row['return_pct'])}）"
            out.append(f"{label(row['name'], row['code'])} {row['shares']}株・{row['bought_on']} 買付{change}："
                       + "／".join(ACTIONS[a] for a in hit))
        if "disclosure_to_read" in row["alerts"]:
            out.append(f"{label(row['name'], row['code'])}：確認が必要な開示がある")
    for row in [] if morning else (report.get("watchlist") or {}).get("entries", []):
        name = label(row["name"], row["code"])
        if row["status"] == "buy" and (row.get("reasons") or [""])[0].startswith("自動"):
            automatic.append(name)
        elif row["status"] == "buy":
            stop = f"。ただし先に「{'・'.join(row['breaks'])}」が起きていないか確かめる" if row["breaks"] else ""
            out.append(f"監視の{name}：終値の条件を満たした（候補。出す注文は監視リストのページの「今日のまとめ」だけ）{stop}")
        elif row["status"] == "cancel":
            out.append(f"監視の{name}：監視をやめる条件に該当（{'・'.join(row['cancel'])}）")
    if automatic:
        out.append(f"監視の自動の銘柄のうち{len(automatic)}銘柄が、終値の条件を満たした（候補）。出す注文はページの「今日のまとめ」だけ")
    return out


def pending_alerts(reports_dir):
    """The newest report's actions as short texts, once per report: a marker file keeps later runs silent."""
    out, folder = [], Path(reports_dir)
    failed = folder / "check-failed"
    if failed.exists():
        out.append(f"保有の確認に失敗しました（{failed.read_text(encoding='utf-8').strip()}）。売りの条件を判定できていません")
        failed.unlink()
    paths = sorted(folder.glob("????-??-??.json"))
    if paths:
        marker = folder / f"{paths[-1].stem}.notified"
        if not marker.exists():
            out += action_lines(json.loads(paths[-1].read_text(encoding="utf-8")))
            marker.write_text("", encoding="utf-8")
    morning = sorted(folder.glob("????-??-??-preopen.json"))
    if morning:
        marker = folder / f"{morning[-1].stem}.notified"
        if not marker.exists():
            out.append(json.loads(morning[-1].read_text(encoding="utf-8"))["summary"])
            marker.write_text("", encoding="utf-8")
    checks = sorted(folder.glob("????-??-??-disclosures.json"))
    if checks:  # told again when a later check of the same morning found something else
        from . import morning_news

        saved = json.loads(checks[-1].read_text(encoding="utf-8"))
        marker = folder / f"{checks[-1].stem}.notified"
        key = json.dumps([saved["status"], saved["rows"], saved["unread"], saved["held"]], ensure_ascii=False, sort_keys=True)
        told = marker.read_text(encoding="utf-8") if marker.exists() else None
        if told != key:
            out += morning_news.alerts(saved, json.loads(told) if told else None)
            marker.write_text(key, encoding="utf-8")
        out += morning_news.failure_alert(folder, saved["date"])
    return out


def preopen(reports_dir, today, now, fetch, previous, search=None, held=None):
    """The morning check before the open of ``today``: last night's US session and what the check of the previous
    session ``previous`` (made the evening before) asks to do at this open. Only that check counts: an older one
    would show conditions judged on an older close, so without it the orders are reported as undecided.
    ``held`` are the cards of the stocks held for ``today`` (``held_today.cards``). No stock to buy is named here:
    only the page's order plan, made from the list, the holdings and the orders of this morning, says what to order.
    Written once a day as ``<today>-preopen.md``/``.json``."""
    folder = Path(reports_dir)
    path = folder / f"{previous}.json"
    actions = action_lines(json.loads(path.read_text(encoding="utf-8")), morning=True) if path.exists() else None
    view = market_view.preopen(fetch, today, now, search)
    view.update(actions=actions, previous_session=str(previous), summary=market_view.preopen_summary(view, actions))
    if held is not None:
        from . import held_today

        view.update(held=held_today.tasks(held, today))
        if held:
            view["summary"] += f"。保有：{held_today.notice(held)}（ページで手順を見る）"
    lines = market_view.preopen_lines(view, actions)
    publish(folder / f"{today}-preopen.md", "\n".join(lines) + "\n")
    publish(folder / f"{today}-preopen.json", json.dumps(view, ensure_ascii=False, indent=1) + "\n")
    return lines


def summary_lines(report):
    lines = [f"# 保有銘柄の確認 {report['date']}（{report['checked_at'][:16]}）", "",
             f"{report['date']} の終値での記録です。使うのは次の取引日の寄付きまでで、その後は過去の記録です。"
             "新しい買いの注文と、保有株で今日することは、監視リストのページの一番上だけを見ます。", ""]
    total = report["total"]
    lines.append(f"評価額 {total['value_yen']:,.0f}円 / 損益 {total['return_pct']}%（同じ日に TOPIX 連動 ETF（1306）を買った場合"
                 f" {total['topix_pct']}%）" if total["return_pct"] is not None else "評価額を計算できません")
    todo = action_lines(report)
    if todo:
        lines += ["", "## 対応が必要", *[f"- {t}" for t in todo]]
    acct = report.get("account")
    if acct:
        ahead = "上回る" if acct["excess_yen"] >= 0 else "下回る"
        lines += ["", f"## ETF との比較（{acct['since']} から、売ったものも含む）",
                  f"- 個別株の損益 {acct['profit_yen']:+,}円（うち売却済み {acct['realized_yen']:+,}円）。同じ日に同じ金額で"
                  f" ETF（1306）を売買した場合 {acct['etf_profit_yen']:+,}円。ETF を {abs(acct['excess_yen']):,}円{ahead}",
                  f"- 同時に入れた金額は最大 {acct['peak_yen']:,}円。それに対して {signed(acct['profit_pct_of_peak'])}"
                  f"（ETF {signed(acct['etf_pct_of_peak'])}）"]
    read = report.get("disclosures_read")
    if read:
        lines += ["", f"開示の確認：{read['start']}〜{read['end']} の TDnet の一覧（土日・休日を含む。"
                      f"{read['end']} は {read['until'][11:16]} まで）"]
    lines.append("")
    for row in report["positions"]:
        alerts = [LABELS.get(a, f"{a.split('_')[1]}営業日の見直し" if a.startswith("milestone_") else a)
                  for a in row["alerts"]]
        basis = "（約定価格が未入力のため買付日の始値で計算）" if row["entry_basis"] == "open_estimate" else ""
        plan = []
        if row.get("plan"):
            terms = row["plan"]
            limit = f"の指値（{row['target_limit_yen']:,.0f}円）" if row.get("target_limit_yen") else \
                "の指値" if terms.get("target_limit") else ""
            stop = f"の逆指値（{row['stop_order_yen']:,.0f}円）" if row.get("stop_order_yen") else \
                "の逆指値" if terms.get("stop_order") else ""
            close = "目の引け" if terms.get("exit_close") else ""
            parts = ([f"+{terms['target_pct']}%{limit}で利益確定"] if "target_pct" in terms else []) + \
                    ([f"{terms['stop_pct']}%{stop}で損切り"] if "stop_pct" in terms else []) + \
                    ([f"{terms['max_sessions']}営業日{close}で手仕舞い（残り{row['sessions_left']}）"] if "max_sessions" in terms else [])
            plan.append("売りの条件 " + "・".join(parts))
        if row["next_milestone"]:
            plan.append(f"{row['next_milestone']['sessions']}営業日の見直しまで{row['next_milestone']['sessions_until']}営業日")
        if row["next_earnings"]:
            plan.append(f"次の決算 {row['next_earnings']['estimated_date']}"
                        + ("（会社発表）" if row["next_earnings"].get("basis") == "announced" else "ごろ"))
        lines.append(f"- {label(row['name'], row['code'])}：{row['return_pct']}%、ETF比 {row['excess_pct']}pt、"
                     f"{row['sessions_held']}営業日目{basis}" + (f" → {'・'.join(alerts)}" if alerts else ""))
        if plan:
            lines.append(f"  - {'、'.join(plan)}")
        if row.get("breaks"):
            lines.append(f"  - 買った理由が崩れる条件：{'・'.join(row['breaks'])}（自動では判定しない）")
        for news in row["disclosures"]:
            lines.append(f"  - {news['published_at'][:16]} {news['title']} {news['original_url']}")
    card = report.get("scorecard")
    if card:
        lines += ["", "## 見直しの時点の成績（ETF 比、配当・分配金込み。売った銘柄も持ち続けたとみなす）"]
        for s in card["milestones"]:
            reached = [f"{m}営業日 {s[m]['excess_pct']}pt（{s[m]['checked_on']}）" for m in sorted(s, key=str)
                       if m.isdigit()]
            if reached:
                lines.append(f"- {label(s['name'], s['code'], s['bought_on'] + ' 買付')}：{'、'.join(reached)}")
        lines.append(f"- 判定：{card['verdict']['status']}")
    done = report.get("trades")
    if done and done["count"]:
        lines += ["", f"## 売り終わった取引（目標：{done['goal']}）",
                  f"- {done['count']}件：勝率 {done['win_rate']}%、平均の勝ち {signed(done['avg_win_pct'])}、"
                  f"平均の負け {signed(done['avg_loss_pct'])}、1回の平均 {signed(done['mean_pct'])}、"
                  f"最悪 {signed(done['worst_pct'])}、損益 {done['profit_yen']:+,}円",
                  f"- 同じ日に ETF（1306）を売買した場合：勝率 {done['etf_win_rate']}%、1回の平均 "
                  f"{signed(done['etf_mean_pct'])}。ETF を上回った取引 {done['beat_etf_rate']}%",
                  ]
        if len(done["by_exit"]) > 1 or "plan" not in done["by_exit"]:
            for kind, part in done["by_exit"].items():
                lines.append(f"- {EXITS[kind]} {part['count']}件：勝率 {part['win_rate']}%、1回の平均 "
                             f"{signed(part['mean_pct'])}（ETF {signed(part['etf_mean_pct'])}）")
        for t in done["trades"]:
            more = f"、{t['purchases']}回の買付の合計" if t["purchases"] > 1 else ""
            lines.append(f"  - {label(t['name'], t['code'], t['bought_on'] + '→' + t['sold_on'] + more)}：{signed(t['return_pct'])}"
                         f"（ETF {signed(t['etf_pct'])}）、{t['profit_yen']:+,}円、{EXITS[t['exit']]}")
        lines.append(f"- 注：{done['note']}")
    if report.get("watchlist"):
        from . import watchlist as watch
        lines += ["", *watch.lines(report["watchlist"])]
    if report.get("top20"):
        from . import daily_picks
        lines += ["", *daily_picks.lines(report["top20"])]
    if report.get("market"):
        lines += ["", *market_view.lines(report["market"])]
    lines += ["", f"注：{report.get('plan_note', PLAN_NOTE)}"]
    lines += [f"注：{report['price_rule_note']}。個別株の上乗せが検証されるまで、国内株の資金は TOPIX 連動 ETF が既定"]
    if report["missing"]:
        lines += ["", "取得できなかったもの：", *[f"- {m}" for m in report["missing"]]]
    return lines


def milestone_scores(reports_dir, day, today_rows, milestones):
    """Per position, the first checked row at or past each milestone: its return and excess over TOPIX.

    Earlier reports are read as saved, so a score is fixed on the day the milestone is first reached and later
    price data does not change it. ``today_rows`` are the rows of the check being written.
    """
    seen = []
    for path in sorted(Path(reports_dir).glob("????-??-??.json")):
        if path.stem < str(day):
            saved = json.loads(path.read_text(encoding="utf-8"))
            seen += [(saved["date"], row) for row in saved.get("selection", saved.get("positions", []))]
    seen += [(str(day), row) for row in today_rows]
    scores = {}
    for checked, row in seen:
        key = f"{row['code']}@{row['bought_on']}"
        entry = scores.setdefault(key, dict(code=row["code"], name=row.get("name"), bought_on=row["bought_on"]))
        for m in milestones:
            # Reports from before dividends were counted carry only price returns.
            excess = row.get("excess_total_pct", row.get("excess_pct"))
            if str(m) not in entry and row["sessions_held"] >= m and excess is not None:
                entry[str(m)] = dict(checked_on=checked, sessions_held=row["sessions_held"],
                                     return_pct=row.get("total_return_pct", row["return_pct"]), excess_pct=excess,
                                     **({"sold_on": row["sold_on"]} if row.get("sold_on") else {}))
    return list(scores.values())


def verdict(scores):
    """The pre-registered judgment on the user's own picks at ``VERDICT_SESSIONS``, or how far it is from being made."""
    done = [s[str(VERDICT_SESSIONS)] | dict(bought_on=s["bought_on"]) for s in scores if str(VERDICT_SESSIONS) in s]
    dates = {d["bought_on"] for d in done}
    out = dict(positions=len(done), purchase_dates=len(dates),
               note="最初の点検。同じ日の買付や重なる期間は独立でないので、満たしても選び方の力を認定しない")
    if len(done) < VERDICT_MIN_POSITIONS or len(dates) < VERDICT_MIN_DATES:
        out["status"] = (f"最初の点検の前（{VERDICT_SESSIONS}営業日に達した買付 {len(done)}/{VERDICT_MIN_POSITIONS}、"
                         f"買付日 {len(dates)}/{VERDICT_MIN_DATES}）")
        return out
    gaps = [d["excess_pct"] for d in done]
    mean, share = sum(gaps) / len(gaps), sum(g > 0 for g in gaps) / len(gaps)
    out.update(mean_excess_pct=round(mean, 2), beat_share=round(share, 2),
               status="最初の点検：ETF を上回った" if mean > 0 and share >= 0.6
               else "最初の点検：ETF を上回れなかった")
    return out


def relevant_gap(gap, wanted):
    """A TDnet gap matters unless it names another company's row (``"72010 08:59 ..."``)."""
    names_row = len(gap) > 5 and gap[:5].isalnum() and gap[5] == " "
    return not names_row or gap[:4] in wanted


def seen_ids(reports_dir, before):
    """Disclosure ids already reported, and the last check's date."""
    seen, last = set(), None
    for path in sorted(Path(reports_dir).glob("????-??-??.json")):
        if path.stem >= str(before):
            continue
        saved = json.loads(path.read_text(encoding="utf-8"))
        last = date.fromisoformat(saved["date"])
        seen |= set(saved.get("disclosure_ids", []))
    return seen, last


def check(source, holdings_path, reports_dir, day, now, fetch, earnings_for=None, dividends_for=None, market_for=None,
          watchlist_path=None):
    """Write ``reports_dir/<day>.json`` and ``.md`` and return the report.

    ``positions`` are the open holdings. ``selection`` follows every purchase, sold or not, until its last
    milestone as if it were still held, so selling early does not change how the choice of stock is scored.
    ``account`` compares the yen gained by every purchase with the same yen in the ETF over the same days. ``market`` is reference only (``market_view``); it never changes an
    alert. ``watchlist`` checks the watchlist file at ``watchlist_path`` (``stockpilot.watchlist``) when it exists.
    """
    from . import etf
    from . import watchlist as watch
    from .earnings_dates import Dates
    from .valuation import dividend_schedule, next_earnings

    dates = Dates(source, day, lambda text: missing.append(text))
    rules, positions = load(holdings_path)
    bought_so_far = [p for p in positions if p.bought_on <= day]
    open_positions = [p for p in bought_so_far if p.sold_on is None]
    if now < JAPAN.available_from(day):
        raise ValueError("日足の配信目安（17時）以降に実行してください")
    calendar = source.calendar(min([p.bought_on for p in bought_so_far], default=day), day)
    sessions = sorted(d for d, trading in calendar.items() if trading)
    if not sessions or sessions[-1] != day:
        raise ValueError(f"{day} は取引日ではありません")
    snapshots = {day: source.price_snapshot(day)}
    for p in bought_so_far:
        if p.bought_on not in snapshots and p.bought_on in calendar and calendar[p.bought_on]:
            snapshots[p.bought_on] = source.price_snapshot(p.bought_on)
        if p.sold_on is not None and p.sold_on <= day and p.sold_on not in snapshots and calendar.get(p.sold_on):
            snapshots[p.sold_on] = source.price_snapshot(p.sold_on)
        if p.sold_on is not None and p.sold_on <= day:  # the close that decides whether the sale followed the plan
            earlier = [d for d in sessions if p.bought_on <= d < p.sold_on]
            if earlier and earlier[-1] not in snapshots:
                snapshots[earlier[-1]] = source.price_snapshot(earlier[-1])
    missing = []
    seen, last = seen_ids(reports_dir, day)
    start = max([last or day - timedelta(days=30), day - timedelta(days=30),
                 min([p.bought_on for p in open_positions], default=day)])
    watched = [e.code for e in watch.load(watchlist_path)[1] if e.removed_on is None] if watchlist_path else []
    wanted = {p.code[:4] for p in open_positions} | {c[:4] for c in watched}
    found, ids = {}, set(seen)
    for k in range((day - start).days + 1):
        on = start + timedelta(days=k)
        if not wanted:
            continue  # TDnet also lists weekend and holiday disclosures, so every calendar day is read
        cutoff = now if on == day else datetime.combine(on, time(23, 59), JAPAN.timezone)
        rows, gaps = tdnet(cutoff, fetch)
        missing += [f"TDnet {on}: {g}" for g in gaps if relevant_gap(g, wanted)]
        for row in rows:
            if row["code"][:4] in wanted and row["id"] not in ids:
                ids.add(row["id"])
                found.setdefault(row["code"][:4], []).append(
                    dict(id=row["id"], title=row["title"], topics=row["topics"],
                         published_at=row["published_at"].isoformat(), original_url=row["original_url"]))
    disclosures, dividends = {}, {}
    for code in sorted({p.code for p in bought_so_far}):
        try:
            if dividends_for is not None:
                dividends[code] = dividends_for(code)
            else:
                disclosures[code] = source.disclosures(code)
                dividends[code], _ = dividend_schedule(disclosures[code], sessions)
        except Exception as err:  # noqa: BLE001 - dividends are optional; the price return still stands
            dividends[code] = {}
            missing.append(f"{code} 配当: {err}（配当を0円として計算）")
    etf_events = etf.ex_dates(etf.load_distributions(), sessions)

    def row_for(p, until=day):
        bought = snapshots.get(p.bought_on, {})
        row = evaluate(p, day, sessions, snapshots[day].get(p.code), bought.get(p.code),
                       snapshots[day].get(BENCHMARK), bought.get(BENCHMARK), rules, None, [])
        return with_income(row, p, bought.get(p.code), bought.get(BENCHMARK),
                           paid_per_share(dividends.get(p.code), p.bought_on, until),
                           etf.paid_between(etf_events, p.bought_on, day))

    rows = []
    for p in open_positions:
        earnings = None
        try:
            earnings = (earnings_for or (lambda code: dates.apply(code, next_earnings(
                disclosures.get(code) or source.disclosures(code), day))))(p.code)
        except Exception as err:  # noqa: BLE001 - an estimate is optional
            missing.append(f"{p.code} 決算日の推定: {err}")
        bought = snapshots.get(p.bought_on, {})
        row = evaluate(p, day, sessions, snapshots[day].get(p.code), bought.get(p.code),
                       snapshots[day].get(BENCHMARK), bought.get(BENCHMARK), rules, earnings,
                       sorted(found.get(p.code[:4], []), key=lambda n: n["published_at"]))
        rows.append(with_income(row, p, bought.get(p.code), bought.get(BENCHMARK),
                                paid_per_share(dividends.get(p.code), p.bought_on, day),
                                etf.paid_between(etf_events, p.bought_on, day)))
    last_milestone = max(rules["milestones"], default=0)
    selection = []
    for p in bought_so_far:
        row = row_for(p) if p.sold_on is not None else next(r for r in rows if r["code"] == p.code
                                                            and r["bought_on"] == str(p.bought_on))
        if row["sessions_held"] <= last_milestone:
            selection.append({k: row[k] for k in ("code", "name", "bought_on", "sessions_held", "return_pct",
                                                  "total_return_pct", "topix_total_pct", "excess_pct",
                                                  "excess_total_pct")} | {"sold_on": str(p.sold_on) if p.sold_on else None})
    priced = [r for r in rows if r["return_pct"] is not None and r["value_yen"] is not None]
    cost = sum(r["value_yen"] / (1 + r["return_pct"] / 100) for r in priced)
    weights = [r["value_yen"] / (1 + r["return_pct"] / 100) / cost for r in priced] if cost else []
    total = dict(value_yen=sum(r["value_yen"] for r in priced),
                 return_pct=round(sum(r["value_yen"] for r in priced) / cost * 100 - 100, 2) if cost else None,
                 topix_pct=round(sum(w * r["topix_pct"] for w, r in zip(weights, priced)
                                     if r["topix_pct"] is not None), 2) if cost else None)
    lots = sold_lots(bought_so_far, sessions, snapshots, dividends, etf_events, missing)
    report = dict(date=str(day), checked_at=now.isoformat(), rules=rules, total=total,
                  account=account(bought_so_far, rows, lots, missing), trades=trades(lots), positions=rows,
                  closed=[p.to_json() for p in positions if p.sold_on is not None],
                  disclosure_ids=sorted(ids - seen), missing=missing,
                  disclosures_read=dict(start=str(start), end=str(day), until=now.isoformat()) if wanted else None)
    try:
        market, gaps = (market_for or (lambda: market_view.view(source, day, now, fetch)))()
        missing += gaps
    except Exception as err:  # noqa: BLE001 - the market section is reference only
        market = None
        missing.append(f"市場の状況: {err}")
    report["market"] = market
    if watched:
        def earnings_of(code):
            return (earnings_for or (lambda c: dates.apply(c, next_earnings(source.disclosures(c), day))))(code)
        news_of = lambda code: sorted(found.get(code[:4], []), key=lambda n: n["published_at"])
        try:
            report["watchlist"], gaps = watch.report(source, watchlist_path, day, {p.code for p in open_positions},
                                                     earnings_of, news_of)
            missing += gaps
        except (OSError, ValueError, KeyError) as err:
            missing.append(f"監視リスト: {err}")
    from . import daily_picks
    try:
        top = daily_picks.load(reports_dir, day)
        if top is None:
            missing.append(f"自動の上位20: {day} のスクリーニングがない（holdings top20 で作る）")
        else:
            limit = (report.get("watchlist") or {}).get("rules", {}).get("max_names") or watch.DEFAULT_RULES["max_names"]
            report["top20"] = daily_picks.section(top, {p.code for p in open_positions}, report.get("watchlist"), limit)
    except (OSError, ValueError, KeyError) as err:
        missing.append(f"自動の上位20: {err}")
    scores = milestone_scores(reports_dir, day, selection, rules["milestones"])
    report.update(selection=selection, scorecard=dict(milestones=scores, verdict=verdict(scores)),
                  price_rule_note=PRICE_RULE_NOTE, plan_note=PLAN_NOTE)
    out = Path(reports_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{day}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out / f"{day}.md").write_text("\n".join(summary_lines(report)) + "\n", encoding="utf-8")
    return report


TRADE_GOAL = "勝率60%前後で負けを小さくし、最低でも同じ日の ETF に負けない（2026-12-13 に利用者が確認）"
TRADE_NOTE = ("件数が増えても、ここの数字だけで腕や方法の良し悪しは決められない（1回ごとのぶれが大きく、数銘柄ずつでは何年もかかる）。"
              "方法の良し悪しは plan-test（docs/analysis/plan-test）で見る")
EXITS = dict(plan="売りの条件どおり", other="条件に達する前の売り", unknown="条件を確かめられない売り")


def exit_kind(p, sessions, before, bought):
    """Whether the sale followed the plan: one of its conditions held at the close of the session before the sale."""
    if not set(p.plan or {}) & set(PLAN_KEYS):
        return "unknown"
    if p.plan.get("target_limit") and p.price is not None and p.sold_price is not None \
            and float(p.sold_price) >= float(p.price) * (1 + p.plan["target_pct"] / 100) * 0.999:
        return "plan"  # the limit sell at the target filled, possibly on the purchase day
    if p.plan.get("stop_order") and p.price is not None and p.sold_price is not None \
            and float(p.sold_price) <= float(p.price) * (1 + p.plan["stop_pct"] / 100) * 1.001:
        return "plan"  # the stop order filled (at or below its price)
    if p.plan.get("exit_close") and sum(1 for d in sessions if p.bought_on <= d <= p.sold_on) >= p.plan["max_sessions"]:
        return "plan"  # sold at the deadline's close or later
    earlier = [d for d in sessions if p.bought_on <= d < p.sold_on]
    if not earlier:
        return "other"  # sold on the purchase day
    entry, _ = entry_level(p, bought)
    ret = pct(before.adjusted_close if before else None, entry)
    if set(plan_alerts(p.plan, ret, len(earlier), 0)) & {"plan_target", "plan_stop", "plan_time"}:
        return "plan"
    return "unknown" if ret is None else "other"


def sold_lots(bought_so_far, sessions, snapshots, dividends, etf_events, missing):
    """Each sold purchase: the realized return and yen, and the same yen in the ETF over the same days.

    The return is the sale against the fill (or the purchase day's open) with dividends; the ETF leg is 1306 bought at
    the purchase day's open and sold at the sale day's open with its distributions, since sales are entered at the
    open. Fees and taxes are left out on both sides.
    """
    from . import etf

    done = []
    for p in bought_so_far:
        if p.sold_on is None:
            continue
        bought, sold = snapshots.get(p.bought_on, {}), snapshots.get(p.sold_on, {})
        cost = cost_yen(p, bought.get(p.code))
        a, b = bought.get(BENCHMARK), sold.get(BENCHMARK)
        if cost is None or p.sold_price is None or a is None or b is None or not a.adjusted_open or not b.adjusted_open:
            missing.append(f"{p.code} 売り終わった取引: 取得額・売却価格・ETF の始値のどれかがない")
            continue
        income = float(paid_per_share(dividends.get(p.code), p.bought_on, p.sold_on) * p.shares)
        bench = float((b.adjusted_open + etf.paid_between(etf_events, p.bought_on, p.sold_on)) / a.adjusted_open) - 1
        earlier = [d for d in sessions if d < p.sold_on]
        before = snapshots.get(earlier[-1], {}).get(p.code) if earlier else None
        done.append(dict(code=p.code, name=p.name, bought_on=str(p.bought_on), sold_on=str(p.sold_on), cost_yen=cost,
                         profit_yen=float(p.sold_price * p.shares) + income - cost, etf_profit_yen=cost * bench,
                         exit=exit_kind(p, sessions, before, bought.get(p.code))))
    return done


def trades(lots):
    """Closed trades and the win rate. Purchases of one stock sold on the same day are one trade."""
    groups = {}
    for lot in lots:
        groups.setdefault((lot["code"], lot["sold_on"]), []).append(lot)
    done = []
    for (code, sold_on), part in sorted(groups.items(), key=lambda g: (g[0][1], g[1][0]["bought_on"], g[0][0])):
        cost, gain, bench = (sum(x[k] for x in part) for k in ("cost_yen", "profit_yen", "etf_profit_yen"))
        kinds = {x["exit"] for x in part}
        ret, etf_pct = round(100 * gain / cost, 2), round(100 * bench / cost, 2)
        done.append(dict(code=code, name=part[0]["name"], bought_on=min(x["bought_on"] for x in part), sold_on=sold_on,
                         purchases=len(part), return_pct=ret, etf_pct=etf_pct, excess_pct=round(ret - etf_pct, 2),
                         profit_yen=round(gain), exit=kinds.pop() if len(kinds) == 1 else "other"))
    out = dict(goal=TRADE_GOAL, count=len(done), trades=done)
    if not done:
        return out
    mean = lambda xs: round(sum(xs) / len(xs), 2) if xs else None

    def stats(part):
        rets = [t["return_pct"] for t in part]
        return dict(count=len(part), win_rate=round(100 * sum(r > 0 for r in rets) / len(part)),
                    avg_win_pct=mean([r for r in rets if r > 0]), avg_loss_pct=mean([r for r in rets if r <= 0]),
                    mean_pct=mean(rets), worst_pct=min(rets), profit_yen=sum(t["profit_yen"] for t in part),
                    etf_win_rate=round(100 * sum(t["etf_pct"] > 0 for t in part) / len(part)),
                    etf_mean_pct=mean([t["etf_pct"] for t in part]),
                    beat_etf_rate=round(100 * sum(t["excess_pct"] > 0 for t in part) / len(part)))

    out.update(stats(done), note=TRADE_NOTE, by_exit={
        kind: stats(part) for kind in EXITS if (part := [t for t in done if t["exit"] == kind])})
    return out


def account(bought_so_far, rows, done, missing):
    """Yen gained by every purchase, sold or open, against the same yen in the ETF over exactly the same days.

    An open purchase runs from its purchase day's open to today's close, a sold one to the sale (``done``, the lots
    from ``sold_lots``). Money that is sold and invested again is therefore never counted as new capital, and idle
    cash is on neither side. ``peak_yen`` is the largest amount that was in stocks at the same time; the percentages
    use it, so no starting capital has to be given. Fees and taxes are left out on both sides.
    """
    lots = [(t["bought_on"], t["sold_on"], t["cost_yen"], t["profit_yen"], t["etf_profit_yen"]) for t in done]
    for p in bought_so_far:
        if p.sold_on is not None:
            continue
        row = next((r for r in rows if r["code"] == p.code and r["bought_on"] == str(p.bought_on)
                    and r["shares"] == p.shares), None)
        if row is None or row["cost_yen"] is None or row["value_yen"] is None or row["topix_total_pct"] is None:
            missing.append(f"{p.code} 損益の集計: 株価または ETF の株価なし")
            continue
        lots.append((str(p.bought_on), None, row["cost_yen"], row["value_yen"] + row["dividend_yen"] - row["cost_yen"],
                     row["cost_yen"] * row["topix_total_pct"] / 100))
    if not lots:
        return None
    # Sales and purchases both happen at the open, so money sold in the morning can buy that morning.
    peak = max(sum(cost for start, end, cost, _, _ in lots if start <= day and (end is None or day < end))
               for day in {start for start, *_ in lots})
    mine, bench = sum(x[3] for x in lots), sum(x[4] for x in lots)
    return dict(profit_yen=round(mine), etf_profit_yen=round(bench), excess_yen=round(mine - bench),
                realized_yen=round(sum(x[3] for x in lots if x[1])), open_cost_yen=round(sum(x[2] for x in lots if not x[1])),
                peak_yen=round(peak), profit_pct_of_peak=round(100 * mine / peak, 2) if peak else None,
                etf_pct_of_peak=round(100 * bench / peak, 2) if peak else None, since=min(x[0] for x in lots))
