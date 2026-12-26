import json
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from stockpilot import watch_fill as wf
from stockpilot import watchlist as watch

DAY = date(2026, 12, 17)


def history(close=1000.0, n=80, falls=0, wide=0.02, last=None):
    """Bars (date, o, h, l, c, raw close) ending on DAY, lows ``wide`` under the close; ``falls`` days fell 6%."""
    out = [(DAY - timedelta(days=n - 1 - i), close, close, close * (1 - wide), close, close) for i in range(n)]
    for k in range(falls):  # apart from each other: each is seen from the three closes before it
        at = 20 + 4 * k
        out[at] = out[at][:3] + (close * 0.94,) + out[at][4:]
    if last:
        out[-1] = (DAY, last, last, last * (1 - wide), last, last)
    return out


def entry(code, reason="自分で", below=900.0, until="2027-01-29"):
    return dict(code=code, name=f"N{code}", added_on="2026-12-01", buy=dict(below_sma=20), reasons=[reason],
                cancel=dict(below=below, until=until), plan=dict(target_pct=3.0, stop_pct=-5.0, max_sessions=3))


def stock(code, business=1.0, sector=None):
    return dict(code=code, name=f"N{code}", forward_per=8.0, pbr=1.0, change_20_pct=-3.0, quality=business,
                revision=0.0, sector=sector or code)


class ChooseTest(TestCase):
    def test_both_halves_then_calmest_first(self):
        pool = [stock("10000", 0.9), stock("20000", 0.8), stock("30000", 0.1), stock("40000", 0.7), stock("50000", 0.2),
                stock("60000", 0.1), stock("70000", 1.0), stock("80000", 1.0)]
        bars = {"10000": history(falls=1), "20000": history(), "30000": history(), "40000": history(falls=8),
                "50000": history(falls=9), "60000": history(falls=9), "70000": history(wide=0.04),
                "80000": history()[:-1]}  # moves 4% a day; has no price on the day
        rows = wf.choose(pool, bars, DAY)
        # 30000 is calm but in the worse half by business, 40000 the other way round.
        self.assertEqual([(r["code"], r["rank"]) for r in rows], [("20000", 1), ("10000", 2)])
        self.assertEqual((rows[0]["fall_pct"], rows[1]["fall_pct"]), (0.0, 5.0))

    def test_below_the_average_before_calm(self):
        pool = [stock(c, b) for c, b in (("10000", 1), ("20000", 1), ("30000", 1), ("40000", 0), ("50000", 0), ("60000", 0))]
        bars = {"10000": history(last=1030.0), "20000": history(last=1010.0), "30000": history(falls=1, last=990.0),
                "40000": history(falls=5), "50000": history(falls=5), "60000": history(falls=5)}
        self.assertEqual([(r["code"], r["tier"]) for r in wf.choose(pool, bars, DAY)],
                         [("30000", 0), ("20000", 1), ("10000", 2)])

    def test_fall_rate_counts_falls_within_three_sessions(self):
        self.assertEqual(wf.fall_rate(history(falls=2)), 6 / 60)


class FillTest(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "watchlist.json"

    def write(self, entries, size=4):
        self.path.write_text(json.dumps(dict(rules=dict(max_entries=size), entries=entries)))

    def fill(self, good, held=(), earnings=None, pool=None, closes=None, **options):
        """``good`` pass both halves (in this order); as many worse stocks make up the other half."""
        bad = [f"{9000 + i}0" for i in range(len(good))]
        pool = pool if pool is not None else [stock(c) for c in good] + [stock(c, 0.0) for c in bad]
        bars = {c: history(wide=0.01 + i / 1000) for i, c in enumerate(good)}
        bars.update({c: history(falls=9) for c in bad})
        bars.update({c: history(v) for c, v in (closes or {}).items()})
        options.setdefault("types_for", lambda codes: {})
        with patch.object(wf, "recent_bars", lambda cache, codes, day: {c: bars.get(c, []) for c in codes}):
            return wf.fill(self.path, dict(pool=pool), "cache", DAY, set(held),
                           earnings_for=earnings or (lambda code: None), **options)

    def active(self):
        return [e for e in watch.load(self.path)[1] if e.removed_on is None]

    def test_the_automatic_part_is_the_choice_of_the_day(self):
        self.write([entry("10000"), entry("20000", below=1100.0), entry("30000", "自動：x"), entry("40000", "自動：y")])
        added, removed = self.fill(["40000", "50000", "20000", "60000", "70000", "80000"], held={"50000"},
                                   closes={"10000": 1000.0, "20000": 1000.0, "30000": 1000.0}, reports_dir=self.dir)
        # The user's own stays; 20000 ended, so it is not put back the same day; 30000 is no longer chosen.
        self.assertEqual([e.code for e in removed], ["20000", "30000"])
        self.assertIn("1,100円を下回った", removed[0].removed_reason)
        self.assertIn("上位に入らなかった", removed[1].removed_reason)
        self.assertEqual([e.code for e in self.active()], ["10000", "40000", "60000", "70000"])
        by_code = {e.code: e for e in self.active()}
        self.assertEqual(by_code["10000"].plan["target_pct"], 3.0)  # the user's entry keeps its own plan
        self.assertEqual((by_code["40000"].plan["target_pct"], by_code["40000"].plan["stop_pct"],
                          by_code["40000"].plan["max_sessions"]), (0.5, -3.0, 3))
        new = added[0]
        self.assertEqual(new.buy, dict(below_sma=20))
        self.assertTrue(wf.is_automatic(new))
        self.assertEqual(new.cancel["until"], DAY + timedelta(days=42))
        saved = json.loads(wf.selection_path(self.dir, DAY).read_text())
        self.assertEqual([r["rank"] for r in saved["rows"]], list(range(1, len(saved["rows"]) + 1)))

    def test_no_automatic_entry_when_the_user_turned_it_off(self):
        self.path.write_text(json.dumps(dict(rules=dict(max_entries=2, auto_fill=False),
                                             entries=[entry("10000"), entry("20000", below=1100.0)])))
        added, removed = self.fill(["40000", "50000"], closes={"10000": 1000.0, "20000": 1000.0})
        # 20000 ended under its own price: its slot stays empty.
        self.assertEqual(([e.code for e in removed], added), (["20000"], []))
        self.assertEqual([e.code for e in self.active()], ["10000"])
        with self.assertRaises(ValueError):
            self.path.write_text(json.dumps(dict(rules=dict(auto_fill="no"), entries=[])))
            watch.load(self.path)

    def test_held_automatic_entry_stays(self):
        self.write([entry("30000", "自動：x")])
        _, removed = self.fill(["40000"], held={"30000"}, closes={"30000": 1000.0})
        self.assertEqual(removed, [])
        self.assertEqual([e.code for e in self.active()], ["30000", "40000"])

    def test_two_a_sector(self):
        self.write([])
        pool = [stock(c, 1.0, "銀行") for c in ("10000", "20000", "30000")] + [stock("40000")] \
            + [stock(f"{9000 + i}0", 0.0) for i in range(4)]
        added, _ = self.fill(["10000", "20000", "30000", "40000"], pool=pool)
        self.assertEqual([e.code for e in added], ["10000", "20000", "40000"])

    def test_results_in_the_holding_days_skipped(self):
        self.write([], size=2)
        soon = dict(estimated_date=DAY + timedelta(days=1))
        added, _ = self.fill(["40000", "50000", "60000"], earnings=lambda code: soon if code == "40000" else None)
        self.assertEqual([e.code for e in added], ["50000", "60000"])

    def test_without_a_pool_or_prices_the_list_is_left(self):
        self.write([entry("30000", "自動：x")])
        before = self.path.read_text()
        self.assertEqual(self.fill([], pool=[], closes={"30000": 1000.0}), ([], []))
        self.assertEqual(self.fill([], pool=[stock("50000")]), ([], []))
        self.assertEqual(self.path.read_text(), before)

    def test_down_types_left_out(self):
        self.write([entry("10000", "自動：x"), entry("20000")])
        kinds = {"10000": ["E"], "20000": ["C"], "40000": ["D"], "50000": ["A"]}
        added, removed = self.fill(["10000", "40000", "50000", "60000"], closes={"10000": 1000.0, "20000": 1000.0},
                                   reports_dir=self.dir, types_for=lambda codes: {c: kinds.get(c, []) for c in codes})
        self.assertEqual([e.code for e in removed], ["10000"])
        self.assertIn("下がる型 E 赤字", removed[0].removed_reason)
        self.assertEqual([e.code for e in added], ["50000", "60000"])  # 40000 is chosen but of a down type
        self.assertEqual([e.code for e in self.active()], ["20000", "50000", "60000"])  # the user's own stays
        saved = json.loads(wf.selection_path(self.dir, DAY).read_text())
        self.assertEqual(saved["types"]["20000"], ["C"])
        self.assertEqual({r["code"]: r["types"] for r in saved["rows"]}["40000"], ["D"])


class StockTypesTest(TestCase):
    def test_theme_surge_without_profit_is_f(self):
        from stockpilot import stock_types as st

        closes = [100.0] * 230 + [100.0 + 3 * i for i in range(1, 21)]  # +60% in 20 sessions
        turnover = [1.0] * 170 + [4.0] * 20
        surge = st.price_facts(closes, 160.0, turnover)
        self.assertAlmostEqual(surge["turn_ratio"], 4.0)
        self.assertIn("F", st.classify(dict(surge, q_loss=True)))
        self.assertNotIn("F", st.classify(dict(surge, q_loss=False, q_yoy=0.3)))  # profit behind it
        self.assertNotIn("F", st.classify(dict(st.price_facts(closes, 160.0, [1.0] * 190), q_loss=True)))
        self.assertEqual(st.mark(["E", "F"]), "下がる型 E 赤字、荒い型 F テーマの急騰後")
