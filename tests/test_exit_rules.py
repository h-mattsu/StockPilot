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


class SlotValueV11Test(unittest.TestCase):
    none = staticmethod(lambda a, b: 0.0)

    def test_a_slot_without_entry_stays_in_cash(self):
        path = flat()
        path[1] = None
        self.assertEqual(er.slot_value(path, self.none, flat(), self.none), (1.0, "cash"))

    def test_a_delisting_without_successor_is_sold_at_the_last_close(self):
        path = flat()
        for k in range(41, er.HORIZON + 1):
            path[k] = None
        path[40] = (100.0, 90.0)
        value, kind = er.slot_value(path, self.none, flat(), self.none)
        self.assertEqual(kind, "delisted_cash")
        self.assertAlmostEqual(value, (1 - er.FEE) / 100 * 90 * (1 - er.FEE))

    def test_dividends_are_paid_until_the_sale(self):
        paid = lambda a, b: 3.0 if a < 30 <= b else 0.0   # ex-date at session 30
        value, kind = er.slot_value(flat(), paid, flat(), self.none)
        self.assertEqual(kind, "hold")
        self.assertAlmostEqual(value, (1 - er.FEE) / 100 * (100 * (1 - er.FEE) + 3))
        path = flat()
        path[10] = (95.0, 79.0)
        path[11] = (78.0, 78.0)
        stopped, kind = er.slot_value(path, paid, flat(), self.none, stop=0.20)
        self.assertEqual(kind, "stop")
        self.assertAlmostEqual(stopped, (1 - er.FEE) / 100 * 78 * (1 - er.FEE))   # sold before the ex-date

    def test_review_compares_with_the_etf_including_its_distribution(self):
        etf = flat(300.0)
        etf_paid = lambda a, b: 6.0 if a < 15 <= b else 0.0   # ETF ex-date inside the first 20 sessions
        path = flat()
        path[er.REVIEW_AT] = (100.0, 101.0)   # +1% beats the ETF price (0%) but not price + 2% distribution
        value, kind = er.slot_value(path, self.none, etf, etf_paid, review=True)
        self.assertEqual(kind, "review")
        self.assertEqual(er.slot_value(path, self.none, etf, self.none, review=True)[1], "hold")
