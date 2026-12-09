import unittest

from stockpilot import exit_rules as er

F = (1 - er.FEE) ** 2


def flat(price=100.0):
    return [(price, price) for _ in range(er.HORIZON + 1)]


class PositionValueTest(unittest.TestCase):
    def test_hold_values_the_60th_close(self):
        path = flat()
        path[er.HORIZON] = (100.0, 110.0)
        value, kind = er.position_value(path, flat())
        self.assertEqual(kind, "hold")
        self.assertAlmostEqual(value, 1.10 * F)

    def test_stop_sells_at_the_next_open(self):
        path = flat()
        path[10] = (95.0, 80.0)  # close at 80% of the entry
        path[11] = (78.0, 79.0)
        value, kind = er.position_value(path, flat(), stop=0.20)
        self.assertEqual(kind, "stop")
        self.assertAlmostEqual(value, 0.78 * F)
        self.assertEqual(er.position_value(path, flat(), stop=0.15)[1], "stop")
        self.assertEqual(er.position_value(path, flat())[1], "hold")

    def test_a_close_just_above_the_stop_does_not_trigger(self):
        path = flat()
        path[10] = (95.0, 80.01)
        self.assertEqual(er.position_value(path, flat(), stop=0.20)[1], "hold")

    def test_review_switches_a_laggard_into_topix(self):
        path = flat()
        path[er.REVIEW_AT] = (100.0, 99.0)  # -1% against TOPIX +0%
        path[er.REVIEW_AT + 1] = (98.0, 98.0)
        topix = flat(1000.0)
        topix[er.HORIZON] = (1000.0, 1100.0)
        value, kind = er.position_value(path, topix, review=True)
        self.assertEqual(kind, "review")
        self.assertAlmostEqual(value, 0.98 * F * 1.10 * F)

    def test_review_keeps_a_leader(self):
        path = flat()
        path[er.REVIEW_AT] = (100.0, 101.0)
        self.assertEqual(er.position_value(path, flat(1000.0), review=True)[1], "hold")

    def test_missing_entry_or_exit_is_not_valued(self):
        path = flat()
        path[1] = None
        self.assertEqual(er.position_value(path, flat()), (None, "no_entry"))
        path = flat()
        path[er.HORIZON] = None
        self.assertEqual(er.position_value(path, flat()), (None, "no_exit"))

    def test_a_suspended_day_is_skipped(self):
        path = flat()
        path[10] = None
        path[er.HORIZON] = (100.0, 90.0)
        self.assertEqual(er.position_value(path, flat(), stop=0.20)[1], "hold")


class RegimeAndSummaryTest(unittest.TestCase):
    def test_above_sma_needs_200_closes(self):
        self.assertIsNone(er.above_sma([1.0] * 199))
        self.assertTrue(er.above_sma([1.0] * 199 + [2.0]))
        self.assertFalse(er.above_sma([1.0] * 200))

    def test_regime_down_day_holds_cash(self):
        up = flat()
        up[er.HORIZON] = (100.0, 120.0)
        returns, _, _, _, _ = er.judgment_day([up], flat(1000.0), regime_up=False)
        self.assertEqual(returns["G"], 0.0)
        self.assertGreater(returns["H"], 19)

    def test_block_bootstrap_is_reproducible(self):
        diffs = [0.5, -0.2, 0.1, 0.3, -0.1, 0.0, 0.4]
        self.assertEqual(er.block_bootstrap(diffs, reps=500), er.block_bootstrap(diffs, reps=500))
        self.assertLessEqual(er.block_bootstrap(diffs, reps=500), sum(diffs) / len(diffs))

    def test_summary_marks_a_rare_regime_as_not_assessable(self):
        days = [dict(date=f"2023-0{m}-01", regime_up=True, topix_pct=1.0,
                     returns={r: 1.0 for r in er.RULES}) for m in range(1, 8)]
        summary = er.summarize(days)
        self.assertIn("評価不能", summary["G"]["adopted"])
        self.assertEqual(summary["S20"]["vs_h"], dict(better=0, same=7, worse=0))
        self.assertFalse(summary["S20"]["adopted"]["return_improvement"])


if __name__ == "__main__":
    unittest.main()
