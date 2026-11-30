import unittest

from stockpilot.portfolio import compare_allocations


class PortfolioTests(unittest.TestCase):
    def test_stress_budget_and_purchase_limit(self):
        cutoff = "2025-10-17T23:59:00+09:00"
        horizon = "2026-04-20"

        def instrument(code, price, mode, action, gain, loss):
            case = dict(code=code, mode=mode, horizon_end=horizon)
            if mode == "holding":
                case["position"] = {"shares": 200}
            return dict(price_yen=price, lot=100, expected_return_pct=gain, stress_loss_pct=loss,
                        assessment=dict(as_of=cutoff, case=case, decision=dict(
                            action=action, limit_price_yen=110 if mode == "entry" else None)))

        plan = dict(as_of=cutoff, horizon_end=horizon, cash_yen=0, fee_bps=10,
                    max_loss_pct=10, max_weight_pct=100, instruments={
                        "94330": instrument("94330", 100, "holding", "keep", 3, 15),
                        "45020": instrument("45020", 120, "entry", "buy", 8, 8),
                    }, alternatives={
                        "trim": {"94330": 100},
                        "unfunded": {"45020": 100},
                        "replace": {"94330": 0, "45020": 100},
                    })
        report = compare_allocations(plan)
        self.assertEqual(report["proposal_for_user_review"], "trim")
        items = {item["name"]: item for item in report["outcomes"]}
        self.assertTrue(items["keep_current"]["constraints"])
        self.assertTrue(any("現金" in m for m in items["unfunded"]["constraints"]))
        self.assertTrue(any("上限" in m for m in items["replace"]["constraints"]))
        plan["instruments"]["45020"]["assessment"]["decision"]["limit_price_yen"] = 120
        self.assertEqual(compare_allocations(plan)["proposal_for_user_review"], "replace")
        plan["max_weight_pct"] = 55
        self.assertEqual(compare_allocations(plan)["proposal_for_user_review"], "trim")
        plan["instruments"]["45020"]["assessment"]["case"]["horizon_end"] = "2026-05-01"
        with self.assertRaises(ValueError):
            compare_allocations(plan)

    def test_program_estimates_override_manual_assumptions(self):
        from stockpilot.quantitative import RULE_VERSION

        day = "2025-10-17T17:00:00+09:00"
        case = dict(code="94330", mode="holding", horizon_end="2025-11-18",
                    position={"shares": 200})
        plan = dict(as_of=day, horizon_end=case["horizon_end"], cash_yen=0, fee_bps=0,
                    max_loss_pct=10, max_weight_pct=100, alternatives={"trim": {"94330": 100}},
                    instruments={"94330": dict(price_yen=100, lot=100, expected_return_pct=99,
                        stress_loss_pct=0, assessment=dict(as_of=day, case=case,
                                                          decision=dict(action="keep")))})
        quote = dict(as_of=day, rule_version=RULE_VERSION, symbols={"94330": {
            "metrics":{"close_yen":100}, "horizons":{"20":dict(expected_return_pct=3, stress_loss_pct=15)}}})
        result = compare_allocations(plan, quote, 20)
        self.assertEqual(result["proposal_for_user_review"], "trim")
        self.assertEqual(result["quantitative_basis"]["expected_return_pct"]["94330"], 3)
        quote["symbols"]["94330"]["horizons"]["20"]["stress_loss_pct"] = None
        with self.assertRaises(ValueError):
            compare_allocations(plan, quote, 20)
