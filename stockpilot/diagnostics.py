"""Freeze and score five-session forecasts and equal-capital selection comparisons."""

from math import isfinite
from statistics import fmean

from .backtest import validate_overlays
from .quantitative import digest

RULE_VERSION = "five-session-comparison-v1"


def freeze(inputs, overlays, config):
    validate_overlays(inputs, overlays, config["universe"])
    fee = float(config["fee_bps"]) / 10_000
    max_weight = float(config["max_weight_pct"]) / 100
    max_loss = float(config["max_loss_pct"])
    if not 0 <= fee < 1 or not 0 < max_weight <= 1 or not 0 < max_loss <= 100:
        raise ValueError("Invalid comparison costs or budget")
    signals = {}
    for day, value in inputs.items():
        expected, stress, missing = {}, {}, {}
        for code, row in value["symbols"].items():
            horizon = row["horizons"]["5"]
            mean = horizon["expected_return_pct"]
            if mean is not None:
                if not isfinite(mean):
                    raise ValueError(f"{day} {code}: invalid expected return")
                expected[code] = mean
            reasons = []
            if mean is None:
                reasons.append("expected_return_unavailable")
            elif mean <= 200 * fee:
                reasons.append("expected_return_below_cost")
            downside = horizon["stress_loss_pct"]
            if downside is not None and not 0 <= downside <= 100:
                raise ValueError(f"{day} {code}: invalid stress loss")
            if downside is None:
                reasons.append("stress_unavailable")
            relative = row["relative"]["market20_pp"]
            if relative is None:
                reasons.append("market_comparison_unavailable")
            elif relative <= 0:
                reasons.append("relative_return_not_positive")
            if reasons:
                missing[code] = reasons
            else:
                stress[code] = downside
        candidates = sorted(stress, key=lambda c: (-expected[c], c))
        views = overlays[day]["issues"]
        allowed = [c for c in candidates if views[c]["view"] == "allow"]
        quant = next(iter(candidates), None)
        ai = next(iter(allowed), None)
        fraction = None
        selection_stress = None
        if quant and ai:
            selection_stress = max(stress[quant], stress[ai])
            affordable = min(max_weight, 1 / (1 + fee))
            fraction = min(affordable, max_loss / selection_stress) if selection_stress else affordable
        signals[day] = dict(as_of=value["as_of"], expected=expected, ai_pick=ai, quant_pick=quant,
                            invested_fraction=fraction,
                            quant_stress_pct=stress.get(quant), ai_stress_pct=stress.get(ai),
                            ai_screened=[c for c in candidates if c not in allowed],
                            exclusions=missing, input_sha256=digest(value))
    return dict(rule_version=RULE_VERSION, inputs_sha256=digest(inputs), overlays_sha256=digest(overlays),
                config_sha256=digest(config), fee=fee, signals=signals)


def score(frozen, results):
    if (frozen["rule_version"] != RULE_VERSION
            or frozen["inputs_sha256"] != results["input_sha256"]
            or frozen["overlays_sha256"] != results["overlays_sha256"]
            or frozen["config_sha256"] != results["config_sha256"]):
        raise ValueError("Saved comparison and backtest inputs do not match")
    actual = {}
    for row in results["forward_outcomes"]:
        key = (row["signal_date"], row["code"])
        if key in actual:
            raise ValueError("Duplicate daily outcome")
        actual[key] = row["horizons"]["5"]["return_pct"]
    forecasts, pairs, filtered = [], [], []
    counts = dict(both_picked=0, same_pick=0, different_pick=0, only_quant_pick=0,
                  neither_picked=0, missing_pair_returns=0)
    fee = frozen["fee"]
    for day, signal in frozen["signals"].items():
        for code, estimate in signal["expected"].items():
            observed = actual.get((day, code))
            error = None if observed is None else dict(
                prior_mean=abs(observed-estimate), half_mean=abs(observed-estimate/2), flat=abs(observed))
            forecasts.append(dict(day=day, code=code, estimate_pct=estimate, actual_pct=observed, errors=error))
        for code in signal["ai_screened"]:
            filtered.append(dict(day=day, code=code, actual_pct=actual.get((day, code))))
        quant, ai = signal["quant_pick"], signal["ai_pick"]
        if not ai:
            counts["only_quant_pick" if quant else "neither_picked"] += 1
            continue
        counts["both_picked"] += 1
        counts["same_pick" if ai == quant else "different_pick"] += 1
        quant_return, ai_return = actual.get((day, quant)), actual.get((day, ai))
        if quant_return is None or ai_return is None:
            counts["missing_pair_returns"] += 1
            continue
        fraction = signal["invested_fraction"]
        # Equal entry notional. Buy and sell commissions proportional to execution value.
        quant_net = fraction * (quant_return * (1-fee) - 200*fee)
        ai_net = fraction * (ai_return * (1-fee) - 200*fee)
        pairs.append(dict(day=day, quant=quant, ai=ai, invested_fraction=fraction,
                          quant_net_pct=quant_net, ai_net_pct=ai_net, difference_pp=ai_net-quant_net))
    scored = [row["errors"] for row in forecasts if row["errors"] is not None]
    different = [p["difference_pp"] for p in pairs if p["quant"] != p["ai"]]
    return dict(rule_version=RULE_VERSION, frozen_sha256=digest(frozen),
                forecast_count=len(forecasts), scored_count=len(scored),
                mae_pp={k: fmean(e[k] for e in scored) if scored else None
                        for k in ("prior_mean", "half_mean", "flat")},
                paired_counts=counts, average_different_pair_pp=fmean(different) if different else None,
                forecast_rows=forecasts, matched_pairs=pairs, screened_out=filtered)
