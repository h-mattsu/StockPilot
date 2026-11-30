import unittest

from stockpilot.analysis import ModelError
from stockpilot.decision import validate_decision


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.evidence = dict(code="67580", as_of="2026-02-06T00:00:00+09:00",
                             sources={"prices": {"items": [{"id": "price", "close_yen": "3348"}]}})
        self.case = dict(code="67580", mode="holding", horizon_end="2026-06-08",
                         position=dict(entry_date="2025-12-08", entry_price_yen="4285",
                                       shares=200, thesis="利益成長"))
        self.answer = dict(action="sell_partial", reason="購入理由が弱まった",
                           evidence_ids=["price"], thesis_status="weakened",
                           outlook=dict(direction="hold", reason="材料不足", evidence_ids=[]),
                           downside_risk="利益減少", recheck_condition="次の決算",
                           limit_price_yen=None, sell_fraction=0.5)

    def test_partial_sale_preserves_horizon_and_requires_a_fraction(self):
        report = validate_decision(self.evidence, self.case, self.answer)
        self.assertEqual(report["case"]["horizon_end"], "2026-06-08")
        self.assertEqual(report["decision"]["sell_fraction"], 0.5)
        with self.assertRaises(ModelError):
            validate_decision(self.evidence, self.case, {**self.answer, "sell_fraction": 1})

    def test_entry_cannot_use_holding_actions(self):
        case = {k: v for k, v in self.case.items() if k != "position"}
        case["mode"] = "entry"
        with self.assertRaises(ModelError):
            validate_decision(self.evidence, case, self.answer)
        answer = {k: v for k, v in self.answer.items() if k != "thesis_status"}
        answer.update(action="buy", sell_fraction=None, limit_price_yen=3000)
        with self.assertRaises(ModelError):
            validate_decision(self.evidence, case, answer)
        answer.update(outlook=dict(direction="up", reason="伸び", evidence_ids=["unknown"]))
        with self.assertRaises(ValueError):
            validate_decision(self.evidence, case, answer)

    def test_reject_future_acquisition_and_foreign_issue(self):
        case = {**self.case, "position": {**self.case["position"], "entry_date": "2026-02-07"}}
        with self.assertRaises(ValueError):
            validate_decision(self.evidence, case, self.answer)
        with self.assertRaises(ValueError):
            validate_decision(self.evidence, {**self.case, "code": "72030"}, self.answer)
