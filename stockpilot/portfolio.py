"""Compare user-specified allocations on the same date and horizon."""

from datetime import date, datetime
from decimal import Decimal

from .decision import ACTIONS, positive
from .market import JAPAN
from .review import version_info


def nonnegative(value):
    if isinstance(value, bool):
        raise ValueError("0以上の数値を指定してください")
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError("0以上の数値を指定してください")
    return number


def compare_allocations(plan, quantitative=None, horizon=None):
    as_of = datetime.fromisoformat(plan["as_of"])
    if as_of.utcoffset() is None or date.fromisoformat(plan["horizon_end"]) <= as_of.astimezone(JAPAN.timezone).date():
        raise ValueError("評価日時と満期が不正です")
    if quantitative is not None:
        from .quantitative import HORIZONS, RULE_VERSION

        stamp = datetime.fromisoformat(quantitative["as_of"])
        if (stamp.utcoffset() is None or stamp > as_of
                or stamp.astimezone(JAPAN.timezone).date() != as_of.astimezone(JAPAN.timezone).date()
                or quantitative["rule_version"] != RULE_VERSION or horizon not in HORIZONS):
            raise ValueError("定量入力の判断日・版・対象営業日数を確認してください")
    cash = nonnegative(plan["cash_yen"])
    fee = nonnegative(plan["fee_bps"]) / 10_000
    loss_limit = positive(plan["max_loss_pct"])
    weight_limit = positive(plan["max_weight_pct"])
    if loss_limit > 100 or weight_limit > 100 or fee >= 1:
        raise ValueError("損失・配分上限・手数料を確認してください")
    instruments = plan["instruments"]
    if not instruments:
        raise ValueError("銘柄が必要です")

    initial, prices, lots, expected, loss = {}, {}, {}, {}, {}
    for code, row in instruments.items():
        report = row["assessment"]
        case = report["case"]
        if (case["code"] != code or datetime.fromisoformat(report["as_of"]) != as_of
                or case["horizon_end"] != plan["horizon_end"]):
            raise ValueError(f"{code}: 評価日時・満期・銘柄が一致しません")
        if report["decision"]["action"] not in ACTIONS[case["mode"]]:
            raise ValueError(f"{code}: 評価の区分と行動が一致しません")
        initial[code] = (
            positive(case["position"]["shares"]) if case["mode"] == "holding" else Decimal(0)
        )
        prices[code] = positive(row["price_yen"])
        lots[code] = positive(row["lot"])
        if lots[code] != lots[code].to_integral_value():
            raise ValueError(f"{code}: 売買単位は整数で指定してください")
        estimates = row
        if quantitative is not None:
            symbol = quantitative["symbols"].get(code)
            estimates = symbol["horizons"][str(horizon)] if symbol else {}
            if estimates.get("expected_return_pct") is None or estimates.get("stress_loss_pct") is None:
                raise ValueError(f"{code}: 指定期間の期待収益・下振れ推計が不足")
            if prices[code] != positive(symbol["metrics"]["close_yen"]):
                raise ValueError(f"{code}: 比較用株価が定量入力と一致しません")
        expected[code] = Decimal(str(estimates["expected_return_pct"]))
        loss[code] = nonnegative(estimates["stress_loss_pct"])
        if not expected[code].is_finite() or expected[code] < -100 or loss[code] > 100:
            raise ValueError(f"{code}: 期待騰落率・下振れ率が不正です")

    value = cash + sum(initial[c] * prices[c] for c in instruments)
    if value <= 0:
        raise ValueError("評価可能な資産が必要です")
    alternatives = {"keep_current": {}, **plan["alternatives"]}
    if "keep_current" in plan["alternatives"]:
        raise ValueError("keep_current は保有継続の比較条件です")
    outcomes = []
    for label, overrides in alternatives.items():
        if overrides.keys() - instruments.keys():
            raise ValueError(f"{label}: 未登録の銘柄があります")
        targets = {**initial, **{code: nonnegative(q) for code, q in overrides.items()}}
        reasons = []
        fee_paid = Decimal(0)
        balance = cash
        for code, quantity in targets.items():
            change = quantity - initial[code]
            if quantity != quantity.to_integral_value() or (change % lots[code] and quantity != 0):
                reasons.append(f"{code}: 売買単位に合いません")
            if change > 0:
                decision = instruments[code]["assessment"]["decision"]
                if decision["action"] not in ("buy", "add"):
                    reasons.append(f"{code}: 購入・追加購入の評価がありません")
                elif prices[code] > positive(decision["limit_price_yen"]):
                    reasons.append(f"{code}: 購入上限を超えています")
            amount = change * prices[code]
            fee_paid += abs(amount) * fee
            balance -= amount
        balance -= fee_paid
        if balance < 0:
            reasons.append("手数料込みの現金が不足しています")
        for code in targets:
            if targets[code] * prices[code] * 100 > (value - fee_paid) * weight_limit:
                reasons.append(f"{code}: 銘柄配分上限を超えています")
        stress_amount = sum(targets[c] * prices[c] * loss[c] / 100 for c in instruments)
        stress = (fee_paid + stress_amount) * 100 / value
        if stress > loss_limit:
            reasons.append("下振れシナリオが損失上限を超えています")
        expected_gain = sum(targets[c] * prices[c] * expected[c] / 100 for c in instruments)
        gain = (expected_gain - fee_paid) * 100 / value
        outcomes.append(dict(name=label, shares=targets, cash_yen=balance, fee_yen=fee_paid,
                             expected_return_pct=gain, stress_loss_pct=stress, constraints=reasons))
    eligible = [row for row in outcomes if not row["constraints"]]
    proposal = max(eligible, key=lambda r: r["expected_return_pct"])["name"] if eligible else None
    report = dict(**version_info(), as_of=plan["as_of"], horizon_end=plan["horizon_end"],
                  proposal_for_user_review=proposal, outcomes=outcomes, plan=plan)
    if quantitative is not None:
        from .quantitative import digest

        report["quantitative_basis"] = dict(rule_version=quantitative["rule_version"],
            session_horizon=horizon, as_of=quantitative["as_of"], input_sha256=digest(quantitative),
            expected_return_pct=expected, stress_loss_pct=loss)
    return report
