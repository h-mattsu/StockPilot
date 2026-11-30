import unittest

from stockpilot.diagnostics import freeze, score
from stockpilot.quantitative import digest


class DiagnosticsTests(unittest.TestCase):
    def test_same_exposure_and_budget_when_ai_switches_selection(self):
        date = "2026-03-09"
        config = dict(universe={"a": {}, "b": {}}, fee_bps=10, max_weight_pct=45, max_loss_pct=12)

        def symbol(expected, stress):
            return dict(horizons={"5": dict(expected_return_pct=expected, stress_loss_pct=stress)},
                        relative={"market20_pp": 5}, qualitative={"filing": {}})

        inputs = {date: dict(as_of=date+"T17:00:00+09:00",
                             symbols={"a": symbol(4, 40), "b": symbol(2, 20)})}
        overlays = {date: dict(input_sha256=digest(inputs[date]), author="test", issues={
            "a": dict(view="watch", reason="材料不足", evidence_ids=[]),
            "b": dict(view="allow", reason="開示確認", evidence_ids=["filing"])})}
        plan = freeze(inputs, overlays, config)
        chosen = plan["signals"][date]
        self.assertEqual((chosen["quant_pick"], chosen["ai_pick"]), ("a", "b"))
        self.assertEqual(chosen["invested_fraction"], 0.30)
        results = {
            "input_sha256": digest(inputs), "overlays_sha256": digest(overlays), "config_sha256": digest(config),
            "forward_outcomes": [
                dict(signal_date=date, code="a", horizons={"5": {"return_pct": -5}}),
                dict(signal_date=date, code="b", horizons={"5": {"return_pct": 2}}),
            ],
        }
        output = score(plan, results)
        self.assertEqual(output["paired_counts"]["different_pick"], 1)
        self.assertAlmostEqual(output["average_different_pair_pp"], 2.0979)
        self.assertEqual(output["mae_pp"], {"prior_mean": 4.5, "half_mean": 4, "flat": 3.5})
        self.assertEqual(output["screened_out"][0]["code"], "a")
        with self.assertRaises(ValueError):
            score(plan, {**results, "input_sha256": "changed"})
        results["forward_outcomes"][0]["horizons"]["5"]["return_pct"] = None
        output = score(plan, results)
        self.assertEqual(output["scored_count"], 1)
        self.assertIsNone(output["average_different_pair_pp"])
