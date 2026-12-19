from datetime import date, timedelta
from unittest import TestCase

from stockpilot import score_swing as sw


def bar(close, low):
    return [close, close, low, close, 0, 1e9, close, None, False]


class MeasureTest(TestCase):
    def test_fall_rate_looks_three_sessions_ahead(self):
        history = [bar(100, 100) for _ in range(63)]
        history[30] = bar(100, 95)  # seen from the closes of sessions 27, 28 and 29
        self.assertAlmostEqual(sw.fall_rate(history), 3 / 60)
        history[30] = bar(100, 95.1)
        self.assertEqual(sw.fall_rate(history), 0)

    def test_fall_rate_needs_three_known_sessions(self):
        history = [bar(100, 100) for _ in range(62)] + [bar(100, 90)]
        self.assertAlmostEqual(sw.fall_rate(history), 1 / 60)  # only the third close from the end knows all three

    def test_split_rounds_up_and_orders_best_first(self):
        rows = [dict(score=i / 10, tie=str(i)) for i in range(7)]
        self.assertEqual([[r["score"] for r in g] for g in sw.split(rows, "score")],
                         [[0.6, 0.5], [0.4, 0.3], [0.2, 0.1], [0.0], []])


class ScoreTest(TestCase):
    def dates(self):
        """High scores gain, cheap stocks are average, safe stocks stop less often."""
        out = {}
        for k in range(0, 3400, 7):
            rows = []
            for i in range(10):
                sell, why = (101.0, "close") if i < 2 else (100.0, "close")
                if i >= 8:
                    sell, why = 95.0, "stop"
                trade = (100.0, sell, why)
                rows.append(dict(code=str(i), score=1 - i / 10, value=0.5, quality=0.5, revision=0.5, momentum=0.5,
                                 pbr=1.0, listed=i < 4, fall_rate=i / 10, below=True, range=0.02, tie=f"{(i * 3 + k) % 10}",
                                 trades=dict(P1=trade, day=trade, limit=None, hold20=None)))
            out[date(2017, 7, 4) + timedelta(days=k)] = rows
        return out

    def test_verdicts(self):
        verdicts, table = sw.score(self.dates())
        self.assertEqual(verdicts["score"], dict(mean="良い", stops="少ない"))
        self.assertEqual(verdicts["safe"]["stops"], "少ない")
        cell = table["main/P1/0"]
        self.assertEqual(cell["pool"]["B"]["stop_pct"], 20.0)
        self.assertEqual(cell["score_1"]["B"]["mean_pct"], 1.0)
        self.assertEqual(cell["score_5"]["B"]["mean_pct"], -5.0)
        self.assertEqual(table["main/limit/0"]["pool"]["B"]["mean_pct"], 0)  # unfilled orders count as 0
        self.assertEqual(table["main/hold20/0"]["pool"]["B"], dict(dates=0))

    def test_outside_the_page_range_is_left_out(self):
        dates = self.dates()
        for rows in dates.values():
            rows[9]["range"] = 0.05
        self.assertEqual(sw.score(dates)[1]["main/P1/0"]["pool"]["B"]["stop_pct"], 11.1)
