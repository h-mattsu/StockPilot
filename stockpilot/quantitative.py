"""Point-in-time price features and frozen empirical scenario estimates."""
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from math import sqrt
from statistics import fmean, stdev

from .market import JAPAN
from .overseas import context
from .supply import evaluate
from .valuation import snapshot

HORIZONS = (5, 10, 20, 60, 120)
RULE_VERSION = "daily-empirical-v1"


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    return sha256(raw).hexdigest()


def forward_return(sessions, bars, signal_index, horizon, dividends=None):
    """Next-open to horizon-close return. With dividends, a gross total return."""
    entry, end = signal_index + 1, signal_index + horizon
    if end >= len(sessions):
        return None
    window = [bars.get(day) for day in sessions[entry:end + 1]]
    if any(bar is None or not bar.close or bar.close < 0 for bar in window):
        return None
    basis = window[0].open
    if not basis or basis < 0:
        return None
    if dividends is not None:
        # One share bought at the entry open. An entry on the ex-date does not receive it.
        shares, income = 1, 0
        for day, bar in zip(sessions[entry + 1:end + 1], window[1:]):
            shares /= bar.factor
            income += shares * dividends.get(day, 0)
        return float((shares * window[-1].close + income) / basis - 1)
    for bar in window[1:]:
        basis *= bar.factor
    return float(window[-1].close / basis - 1)


def price_features(sessions, bars, index):
    window = []
    for day in reversed(sessions[max(0, index - 120):index + 1]):
        bar = bars.get(day)
        if not bar or not bar.close or bar.close < 0:
            break
        window.append(bar)
    if len(window) < 21:
        return None
    amounts, closes, scale = [], [], 1.0
    for bar in window:
        closes.append(float(bar.close) * scale)
        amounts.append((float(bar.high) * scale, float(bar.low) * scale)
                       if bar.high is not None and bar.low is not None and bar.high >= bar.low > 0 else None)
        scale *= float(bar.factor)
    closes.reverse()
    amounts.reverse()
    returns = [b / a - 1 for a, b in zip(closes, closes[1:])]
    true_ranges = [max(high - low, abs(high - previous), abs(low - previous))
                   for (high, low), previous in zip(amounts[-14:], closes[-15:-1])
                   ] if all(amounts[-14:]) else []
    peak, drawdown = closes[0], 0.0
    for close in closes:
        peak = max(peak, close)
        drawdown = min(drawdown, close / peak - 1)
    return dict(close_yen=closes[-1], atr14_pct=100*fmean(true_ranges)/closes[-1] if true_ranges else None,
                volatility20_annual_pct=100*stdev(returns[-20:])*sqrt(252),
                max_drawdown_pct=100*drawdown, drawdown_sessions=len(closes)-1,
                momentum20_pct=100*(closes[-1]/closes[-21]-1),
                momentum60_pct=100*(closes[-1]/closes[-61]-1) if len(closes) >= 61 else None)


def scenarios(sessions, bars, calibration_start, calibration_end):
    calibration = [d for d in sessions if calibration_start <= d <= calibration_end]
    output = {}
    for horizon in HORIZONS:
        samples = [forward_return(calibration, bars, i, horizon)
                   for i in range(len(calibration) - horizon)]
        samples = sorted(r for r in samples if r is not None)
        output[str(horizon)] = dict(sample_count=len(samples),
            expected_return_pct=100*fmean(samples) if len(samples) >= 25 else None,
            worst_decile_pct=100*samples[(len(samples)-1)//10] if len(samples) >= 25 else None)
    return output


def plain(value):
    """JSON-stable form: floats for numbers and ISO strings for times."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def fundamentals(disclosures, bars, day, ahead=None):
    """``ahead`` (optional sorted trading days after ``day``) makes the dividend ex-date exact."""
    cutoff = JAPAN.available_from(day)
    bar = bars.get(day)
    factors = {d: q.factor for d, q in bars.items() if d <= day}
    result = snapshot(disclosures, cutoff, bar.close if bar else None, day, factors, ahead)
    for key, field in (("earnings", "weekdays_until"), ("dividend", "weekdays_until_ex")):
        until = result[key].get("sessions_until_ex", result[key].get(field))
        # Weekday counts ignore exchange holidays, so the flags are approximate (exact for a calendar ex-date).
        result[key]["within_horizon_approx"] = (
            None if until is None else {str(h): until <= h for h in HORIZONS})
    return plain(result)


def dated_inputs(sessions, prices, config, disclosures=None, supply=None, overseas=None, ahead=None):
    start, end = (date.fromisoformat(config[k]) for k in ("calibration_start","calibration_end"))
    windows = [(date.fromisoformat(a), date.fromisoformat(b)) for a,b in config["validation_windows"]]
    if not windows or start >= end or end >= windows[0][0] or any(a > b for a,b in windows):
        raise ValueError("Calibration must end before all validation windows")
    if any(b >= c for (_,b),(c,_) in zip(windows, windows[1:])):
        raise ValueError("Validation windows must be ordered and disjoint")
    if config.get("overseas") and overseas is None:
        raise ValueError("overseas を有効にした場合は米国市場のデータが必要です")
    if config.get("supply_demand") and supply is None:
        raise ValueError("supply_demand を有効にした場合は需給データが必要です")
    if config.get("fundamentals") and (disclosures is None or set(config["universe"]) - disclosures.keys()):
        raise ValueError("fundamentals を有効にした場合は全対象銘柄の財務サマリーが必要です")
    calibration = {code: scenarios(sessions, prices[code], start, end) for code in config["universe"]}
    output = {}
    for index, day in enumerate(sessions):
        if not any(a <= day <= b for a,b in windows):
            continue
        reference = price_features(sessions, prices[config["benchmark"]], index)
        inputs = {}
        for code, row in config["universe"].items():
            metrics = price_features(sessions, prices[code], index)
            peer = price_features(sessions, prices[row["peer"]], index) if row.get("peer") else None
            missing = []
            if not metrics:
                missing.append("20営業日の連続した株価が不足")
            elif metrics["atr14_pct"] is None:
                missing.append("ATR用の日足が不足")
            relative = {}
            for label, base in (("market", reference), ("peer", peer)):
                if not base:
                    missing.append(f"{label}の比較データが不足")
                for days in (20, 60):
                    key = f"momentum{days}_pct"
                    stock_move, base_move = (metrics or {}).get(key), (base or {}).get(key)
                    relative[f"{label}{days}_pp"] = (stock_move-base_move
                                                   if stock_move is not None and base_move is not None else None)
            estimates = {}
            for horizon, sample in calibration[code].items():
                stress = None
                if metrics and metrics["atr14_pct"] is not None and sample["worst_decile_pct"] is not None:
                    stress = min(100.0, max(0, -sample["worst_decile_pct"], -metrics["max_drawdown_pct"],
                        sqrt(int(horizon))*metrics["atr14_pct"],
                        sqrt(int(horizon)/252)*metrics["volatility20_annual_pct"]))
                estimates[horizon] = {**sample, "stress_loss_pct": stress}
                if stress is None:
                    missing.append(f"{horizon}営業日の下振れ推計が不足")
            inputs[code] = dict(metrics=metrics, relative=relative, horizons=estimates, missing=missing)
            if config.get("fundamentals"):
                inputs[code]["fundamentals"] = fundamentals(disclosures[code], prices[code], day, ahead)
            if config.get("supply_demand"):
                rows, unavailable = supply[code]
                summary, gaps = evaluate(rows, JAPAN.available_from(day))
                inputs[code]["supply_demand"] = plain(dict(summary, missing=unavailable + gaps))
        key = day.isoformat()
        output[key] = dict(as_of=JAPAN.available_from(day).isoformat(),
                           rule_version=RULE_VERSION, calibration_end=end.isoformat(),
                           benchmark=config["benchmark"], symbols=inputs)
        if config.get("overseas"):
            items, gaps = context(overseas, JAPAN.available_from(day))
            output[key]["market_context"] = plain(dict(us_markets=items, missing=gaps))
    if any(not any(a <= date.fromisoformat(d) <= b for d in output) for a,b in windows):
        raise ValueError("One or more validation windows have no trading sessions")
    return output
