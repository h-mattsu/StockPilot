"""Daily cash-and-stock replay with next-session execution and an audit trail."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_FLOOR
from math import sqrt
from statistics import fmean, stdev

from .quantitative import HORIZONS, RULE_VERSION, dated_inputs, digest, forward_return
from .review import version_info

D = Decimal


def lots(amount, lot):
    return max(D(0), (amount / lot).to_integral_value(rounding=ROUND_FLOOR) * lot)


@dataclass
class Account:
    cash: Decimal
    inventory: dict = field(default_factory=dict)
    trades: list = field(default_factory=list)
    daily: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    income: list = field(default_factory=list)

    def shares(self, code):
        return sum((row[0] for row in self.inventory.get(code, [])), D(0))

    def apply_split(self, code, factor):
        if factor != 1:
            for row in self.inventory.get(code, []):
                row[0] /= factor
                row[1] *= factor

    def worth(self, quotes, today, attribute="close"):
        value = self.cash
        for code in self.inventory:
            shares = self.shares(code)
            if not shares:
                continue
            quote = quotes[code].get(today)
            price = getattr(quote, attribute) if quote else None
            if price is None or price <= 0:
                return None
            value += shares * price
        return value

    def execute(self, targets, quotes, trade_date, fee, units, signal, dividends=None):
        for code in self.inventory.keys() | targets.keys():
            quote = quotes[code].get(trade_date)
            if quote:
                self.apply_split(code, quote.factor)
        for code in sorted(self.inventory):
            # Shares held before the ex-date open receive the dividend, even if sold at that open.
            per_share = (dividends or {}).get(code, {}).get(trade_date)
            shares = self.shares(code)
            if per_share and shares:
                self.cash += shares * per_share
                self.income.append(dict(code=code, ex_date=str(trade_date), shares=shares,
                                        dividend_per_share_yen=per_share, amount_yen=shares * per_share))
        if not targets:
            return
        proposed = {}
        for code, target in targets.items():
            quote = quotes[code].get(trade_date)
            if not target and not self.shares(code):
                continue
            if not quote or not quote.open or quote.open <= 0:
                self.missing.append(dict(date=str(trade_date), code=code, reason="始値欠損。注文失効"))
                continue
            lot = units[code]
            target = target / quote.factor
            current = self.shares(code)
            delta = target - current
            proposed[code] = -current if not target else lots(abs(delta), lot) * (1 if delta > 0 else -1)
        for code in sorted(proposed, key=lambda c: (proposed[c] >= 0, c)):
            delta = proposed[code]
            price = quotes[code][trade_date].open
            if delta > 0:
                delta = min(delta, lots(self.cash / (price * (1 + fee)), units[code]))
            if not delta:
                continue
            cost = abs(delta) * price * fee
            realized = None
            if delta > 0:
                self.inventory.setdefault(code, []).append([delta, price * (1 + fee)])
            else:
                remaining, basis = -delta, D(0)
                entries = self.inventory[code]
                while remaining > 0:
                    take = min(remaining, entries[0][0])
                    basis += take * entries[0][1]
                    entries[0][0] -= take
                    remaining -= take
                    if not entries[0][0]:
                        entries.pop(0)
                realized = -delta * price - cost - basis
            self.cash -= delta * price + cost
            self.trades.append(dict(code=code, date=str(trade_date), signal_at=signal, shares=delta,
                                    price_yen=price, fee_yen=cost, realized_pnl_yen=realized))


def metrics(account, initial, dividends=False):
    values = [initial, *(row["equity_yen"] for row in account.daily)]
    results = dict(sessions=len(account.daily), trades=len(account.trades),
                   trade_cost_yen=sum(t["fee_yen"] for t in account.trades))
    if dividends:
        results["dividend_income_yen"] = sum((row["amount_yen"] for row in account.income), D(0))
    realized = [t["realized_pnl_yen"] for t in account.trades if t["realized_pnl_yen"] is not None]
    gains = [v for v in realized if v > 0]
    losses = [-v for v in realized if v < 0]
    results.update(closed_sales=len(realized), win_rate_pct=100*len(gains)/len(realized) if realized else None,
                   payoff_ratio=(sum(gains)/len(gains))/(sum(losses)/len(losses)) if gains and losses else None)
    if None in values:
        return dict(**results, cumulative_return_pct=None, max_drawdown_pct=None, sharpe=None,
                    missing="保有中の終値が欠損。上場廃止等の清算価格を確認してください")
    daily = [float(b/a-1) for a,b in zip(values, values[1:])]
    peak, mdd = initial, D(0)
    for value in values:
        peak = max(peak, value)
        mdd = min(mdd, value/peak-1)
    volatility = stdev(daily) if len(daily) > 1 else 0
    return dict(**results, cumulative_return_pct=100*(values[-1]/initial-1), max_drawdown_pct=100*mdd,
                sharpe=sqrt(252)*fmean(daily)/volatility if volatility else None)


def validate_overlays(inputs, overlays, symbols):
    if set(overlays) != set(inputs):
        raise ValueError("AI判断は評価対象の全営業日分が必要です")
    for day, item in overlays.items():
        if item["input_sha256"] != digest(inputs[day]) or not item["author"].strip():
            raise ValueError(f"{day}: AI判断と入力版が一致しません")
        if set(item["issues"]) != set(symbols):
            raise ValueError(f"{day}: AI判断は全対象銘柄分が必要です")
        for code, row in item["issues"].items():
            if row["view"] not in ("allow", "watch", "avoid") or not row["reason"].strip():
                raise ValueError(f"{day} {code}: AI判断または理由が不正です")
            if not set(row["evidence_ids"]) <= set(inputs[day]["symbols"][code].get("qualitative", {})):
                raise ValueError(f"{day} {code}: 未提供の定性材料を参照しています")
            if row["view"] != "watch" and not row["evidence_ids"]:
                raise ValueError(f"{day} {code}: 売買を許可する判断には定性材料が必要です")


def strategy_targets(account, budget, inputs, config, views):
    reasons, candidates = {}, {}
    horizon = str(config["sizing_horizon"])
    for code, row in inputs["symbols"].items():
        held = account.shares(code)
        view = views[code]["view"] if views else "allow"
        estimate = row["horizons"][horizon]
        stress = estimate["stress_loss_pct"]
        expected = estimate["expected_return_pct"]
        trend = row["relative"]["market20_pp"]
        fee_roundtrip_pct = 2*float(config["fee_bps"])/100
        if view == "avoid":
            reasons[code] = "定性評価で回避"
        elif (budget is None or stress is None or expected is None or trend is None
              or row["relative"]["peer20_pp"] is None):
            reasons[code] = "必要データ不足。既存数量を維持"
            if held:
                candidates[code] = None
        elif expected > fee_roundtrip_pct and trend > 0 and (held or view == "allow"):
            reasons[code] = "費用超過の期待値と対市場相対騰落を確認"
            candidates[code] = stress
        else:
            reasons[code] = "定量条件または新規の定性条件を満たさない"
    targets = {code: D(0) for code in inputs["symbols"]}
    locked = any(stress is None for stress in candidates.values())
    for code, stress in candidates.items():
        held = account.shares(code)
        if stress is None or locked:
            targets[code] = held
            continue
        weight = float(config["max_weight_pct"])/100
        if stress:
            weight = min(weight, float(config["max_loss_pct"])/(stress*len(candidates)))
        price = D(str(inputs["symbols"][code]["metrics"]["close_yen"]))
        targets[code] = lots(budget*D(str(weight))/price, D(config["universe"][code]["lot"]))
        if views and views[code]["view"] == "watch":
            targets[code] = min(targets[code], held)
    return targets, reasons


def dividend_events(sessions, config, disclosures):
    """Per-share dividends by ex-date for every traded code, and where each came from."""
    from .valuation import dividend_schedule

    events, basis = {}, {}
    overrides = config.get("dividend_overrides", {})
    for code in sorted({*config["universe"], config["benchmark"]}):
        if code in overrides:
            events[code] = {date.fromisoformat(r["ex_date"]): D(str(r["amount_yen"])) for r in overrides[code]}
            basis[code] = dict(source="config.dividend_overrides")
        elif disclosures and code in disclosures:
            events[code], estimated = dividend_schedule(disclosures[code], sessions)
            basis[code] = dict(source="J-Quants /fins/summary", forecast_used_for_ex_dates=estimated)
        else:
            basis[code] = dict(source=None, missing="配当データなし。配当を0円として計算")
    return events, basis


def replay(sessions, quotes, config, inputs, overlays, disclosures=None, supply=None, overseas=None):
    from datetime import datetime

    from .history import attach_qualitative
    from .overseas import guard, overnight
    from .quantitative import plain

    current_inputs = dated_inputs(sessions, quotes, config, disclosures, supply, overseas)
    attach_qualitative(current_inputs, config)
    if digest(current_inputs) != digest(inputs):
        raise ValueError("保存した判断入力を価格データから再現できません")
    if overlays is not None:
        validate_overlays(inputs, overlays, config["universe"])
    initial = D(str(config["cash_yen"]))
    fee = D(str(config["fee_bps"]))/10_000
    if initial <= 0 or not 0 <= fee < 1 or not all(0 < float(config[k]) <= 100
                                                    for k in ("max_weight_pct", "max_loss_pct")):
        raise ValueError("資金・リスク上限・費用が不正です")
    if config["sizing_horizon"] not in HORIZONS:
        raise ValueError("未対応の評価期間です")
    if date.fromisoformat(config["as_of_universe"]) > date.fromisoformat(config["calibration_start"]):
        raise ValueError("銘柄集合の凍結日は調整開始以前が必要です")
    guard_rule = config.get("overnight_guard")
    if guard_rule is not None and (overseas is None or not set(guard_rule) & {"sp500_drop_pct", "vix_above"}):
        raise ValueError("overnight_guard には sp500_drop_pct か vix_above と米国市場のデータが必要です")
    with_dividends = bool(config.get("dividends"))
    dividends, dividend_basis = dividend_events(sessions, config, disclosures) if with_dividends else ({}, None)
    units = {c: D(r["lot"]) for c,r in config["universe"].items()}
    units[config["benchmark"]] = D(config["benchmark_lot"])
    if any(lot <= 0 or lot != lot.to_integral_value() for lot in units.values()):
        raise ValueError("売買単位には正の整数が必要です")
    results, outcomes = [], []
    for first,last in config["validation_windows"]:
        selected = [(i,d) for i,d in enumerate(sessions) if first <= str(d) <= last]
        methods = ["buy_and_hold", "topix_etf", "quantitative"]
        if overlays is not None:
            methods.append("ai_assisted")
        accounts = {name: Account(initial) for name in methods}
        log = []
        for i,day in selected:
            if i+1 >= len(sessions):
                raise ValueError(f"{day}: 翌営業日の執行データがありません")
            tomorrow = sessions[i+1]
            item = inputs[str(day)]
            for name,account in accounts.items():
                views = overlays[str(day)]["issues"] if name == "ai_assisted" else None
                if name in ("buy_and_hold", "topix_etf"):
                    codes = list(config["universe"]) if name == "buy_and_hold" else [config["benchmark"]]
                    targets, reasons = {}, {code: "期初に等配分し継続保有" for code in codes}
                    if day == selected[0][1]:
                        for c in codes:
                            bar = quotes[c].get(day)
                            if bar and bar.close:
                                targets[c] = lots(initial/len(codes)/(1+fee)/bar.close, units[c])
                            else:
                                account.missing.append(dict(date=str(day), code=c, reason="配分時の終値欠損"))
                else:
                    targets, reasons = strategy_targets(account, account.worth(quotes, day), item, config, views)
                checked = None
                if guard_rule is not None and name in ("quantitative", "ai_assisted"):
                    moves = overnight(overseas, datetime.fromisoformat(item["as_of"]), tomorrow)
                    cancelled = guard(moves, guard_rule)
                    checked = dict(plain(moves), cancelled_purchases=cancelled)
                    if cancelled:
                        # Sales still execute; purchases are withdrawn before the open.
                        targets = {c: min(t, account.shares(c)) for c, t in targets.items()}
                        reasons = {c: f"{r}。寄付前確認で新規購入を取消（{'、'.join(cancelled)}）"
                                   for c, r in reasons.items()}
                before = {c: account.shares(c) for c in targets}
                log.append(dict(strategy=name, as_of=item["as_of"], execution_date=str(tomorrow),
                                rule_version=RULE_VERSION, input_sha256=digest(item),
                                positions=before, target_shares=targets, reasons=reasons, ai=views,
                                actions={c: ("buy" if targets[c]>n else "sell" if targets[c]<n
                                             else "hold" if n else "cash_wait") for c,n in before.items()}))
                if checked is not None:
                    log[-1]["preopen_check"] = checked
                account.execute(targets, quotes, tomorrow, fee, units, item["as_of"], dividends)
                account.daily.append(dict(date=str(tomorrow), equity_yen=account.worth(quotes, tomorrow)))
            for code in sorted(config["universe"]):
                horizons = {}
                for h in HORIZONS:
                    r = forward_return(sessions, quotes[code], i, h)
                    horizons[str(h)] = dict(end_date=str(sessions[i+h]) if i+h < len(sessions) else None,
                                            return_pct=100*r if r is not None else None)
                    if with_dividends:
                        total = forward_return(sessions, quotes[code], i, h, dividends.get(code, {}))
                        horizons[str(h)]["total_return_pct"] = 100*total if total is not None else None
                outcomes.append(dict(code=code, signal_date=str(day), entry_date=str(tomorrow),
                                     horizons=horizons))
        strategies = {}
        for name, a in accounts.items():
            strategies[name] = dict(metrics=metrics(a, initial, with_dividends), trades=a.trades,
                                    daily=a.daily, missing=a.missing)
            if with_dividends:
                strategies[name]["dividends"] = a.income
        results.append(dict(window=[first,last], signals=log, strategies=strategies))
    report = dict(**version_info(), rule_version=RULE_VERSION, config_sha256=digest(config),
                  input_sha256=digest(inputs), overlays_sha256=digest(overlays) if overlays else None,
                  windows=results, forward_outcomes=outcomes)
    if with_dividends:
        report["dividend_basis"] = dict(
            note="税引前の配当を権利落ち日に現金計上（実際の入金は2〜3か月後）。return_pct は株価のみ、"
                 "total_return_pct は配当込み", codes=dividend_basis)
    return report
