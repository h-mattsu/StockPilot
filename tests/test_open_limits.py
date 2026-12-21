import unittest

from stockpilot import open_limits as ol


def bar(time, o, h, l, c):
    return (time, o, h, l, c, 100)


class OpenLimitsTest(unittest.TestCase):
    def test_moved_fill_only_on_days_that_opened_up(self):
        bars = [bar("09:00", 1000, 1001, 995, 996), bar("09:05", 996, 997, 990, 991), bar("09:06", 991, 992, 985, 986)]
        # Opened at the previous close: the page's limit stays and so does its (lack of) fill.
        self.assertEqual(ol.moved_fill(bars, None, 1000, 980), (None, 980))
        # Opened 1% up: the limit moves to the same depth under the open (2% → 990.0 from 1010) from 9:05.
        up = [bar("09:00", 1010, 1011, 995, 996)] + bars[1:]
        filled, moved = ol.moved_fill(up, None, 1000, 980)
        self.assertEqual(moved, 989)
        self.assertEqual(filled[:2], (2, 989))  # 9:05's low 990 is not under 989; 9:06 is

    def test_moved_fill_keeps_a_fill_before_the_move(self):
        bars = [bar("09:00", 1010, 1011, 975, 990), bar("09:05", 990, 991, 985, 986)]
        early = ol.mw.fill(bars, 980)
        self.assertEqual(early[0], 0)
        self.assertEqual(ol.moved_fill(bars, early, 1000, 980), (early, 980))

    def test_moved_fill_opens_under_the_new_limit(self):
        bars = [bar("09:00", 1010, 1012, 1001, 1002), bar("09:05", 985, 990, 984, 988)]
        filled, moved = ol.moved_fill(bars, None, 1000, 980)
        self.assertEqual(moved, 989)
        self.assertEqual(filled, (1, 985, True))

    def test_raised_limit_follows_an_up_gap_and_stops_at_the_close(self):
        self.assertEqual(ol.raised_limit(980, 1000, None), 980)
        self.assertEqual(ol.raised_limit(980, 1000, -1.0), 980)
        self.assertEqual(ol.raised_limit(980, 1000, 1.0), 989)
        self.assertEqual(ol.raised_limit(980, 1000, 5.0), 1000)

    def test_from_open_skips_the_first_minute(self):
        bars = [bar("09:00", 1000, 1040, 960, 1000), bar("09:01", 1000, 1012, 994, 1005)]
        found = ol.from_open(bars)
        self.assertEqual(found["up"][1.0], 1.0)
        self.assertEqual(found["up"][1.5], 0.0)
        self.assertEqual(found["down"][0.5], 1.0)
        self.assertEqual(found["down"][1.0], 0.0)
        self.assertAlmostEqual(found["close"], 0.5)

    def test_gap_and_night_labels(self):
        self.assertEqual(ol.gap_of(-1.0), "≦−1%")
        self.assertEqual(ol.gap_of(0.0), "−0.3〜+0.3%")
        self.assertEqual(ol.gap_of(1.2), "≧+1%")
        self.assertEqual(ol.night_of(1.0), "+1%以上")
        self.assertIsNone(ol.night_of(None))


if __name__ == "__main__":
    unittest.main()
