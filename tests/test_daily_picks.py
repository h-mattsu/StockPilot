import json
import tempfile
from pathlib import Path
from unittest import TestCase

from stockpilot import daily_picks as picks


def screen(codes):
    return dict(status="completed", as_of="2026-12-16", rule_version="candidate-screen-v2", rules={}, eligible=500,
                candidates=[dict(place=i + 1, code=c, name=f"N{c}", close=1000.0 + i, lot_cost_yen=100000.0 + i,
                                 forward_per=9.5, pbr=1.0, returns_pct={"20": 2.0}, score=0.9 - i / 100)
                            for i, c in enumerate(codes)])


class DailyPicksTest(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_saved_and_loaded(self):
        body = picks.save(self.dir, "2026-12-16", screen([f"{1000 + i}0" for i in range(25)]))
        self.assertEqual(len(body["entries"]), 20)
        self.assertEqual(picks.load(self.dir, "2026-12-16"), json.loads(picks.path(self.dir, "2026-12-16").read_text()))
        self.assertIsNone(picks.load(self.dir, "2026-12-17"))
        with self.assertRaises(ValueError):
            picks.save(self.dir, "2026-12-16", dict(status="data_error", reason="x"))

    def test_only_watched_stocks_are_picked(self):
        top = picks.save(self.dir, "2026-12-16", screen(["10000", "20000", "30000", "40000", "50000"]))
        watch = dict(entries=[dict(code="90000", name="W", status="buy", plan=dict(stop_pct=-5.0, max_sessions=20)),
                              dict(code="20000", name="N20000", status="wait", plan={})])
        sec = picks.section(top, {"10000", "60000"}, watch, 5)  # 2 held -> 3 free
        self.assertEqual(sec["free_slots"], 3)
        self.assertEqual([p["code"] for p in sec["picks"]], ["90000"])
        self.assertEqual([e["tag"] for e in sec["entries"]], ["held", "watched", None, None, None])
        text = "\n".join(picks.lines(sec))
        self.assertIn("空き 3枠", text)
        self.assertNotIn("W（9000）", text)  # the list may change after this check: only the page names orders
        self.assertTrue(picks.plan_text(picks.DEFAULT_PLAN).endswith("3営業日目の引け"))
        self.assertIn("← 保有中", text)

    def test_no_free_slot(self):
        top = picks.save(self.dir, "2026-12-16", screen(["10000", "20000"]))
        sec = picks.section(top, {f"{k}0000" for k in range(3, 8)}, None, 5)
        self.assertEqual((sec["free_slots"], sec["picks"]), (0, []))
        self.assertIn("空き 0枠", "\n".join(picks.lines(sec)))

    def test_no_cap_on_names(self):
        top = picks.save(self.dir, "2026-12-16", screen(["10000", "20000"]))
        watch = dict(entries=[dict(code=f"9{k}000", name="W", status="buy", plan={}) for k in range(3)])
        sec = picks.section(top, {f"{k}0000" for k in range(3, 8)}, watch, None)
        self.assertEqual((sec["free_slots"], len(sec["picks"])), (None, 3))
        self.assertIn("空き 上限なし", "\n".join(picks.lines(sec)))


class ShortFilterTest(TestCase):
    def ranked(self, n, sectors=None):
        rows = {}
        for i in range(n):
            code = f"{1000 + i}0"
            rows[code] = dict(place=i + 1, code=code, name=f"N{code}", sector=(sectors or {}).get(code, f"S{i}"),
                              close=1000.0, lot_cost_yen=100000.0, forward_per=9.5, pbr=1.0,
                              returns_pct={"20": 1.0}, score=1 - i / 1000,
                              ranks=dict(quality=0.5, revision=0.6))
        return dict(status="completed", as_of="2026-12-17", rules={}, eligible=n, eligible_codes=sorted(rows),
                    scored=rows, candidates=list(rows.values())[:20])

    def test_top_fifth_left_out_and_places_filled(self):
        from stockpilot.candidates import ScreenRules

        screen = self.ranked(30)
        # Six of 30 reported (20%): the cut is the 24th value, so codes ranked by S3 from the 24th on leave.
        totals = {"10000": 0.05, "10020": 0.03, "10250": 0.01, "10260": 0.004, "10270": 0.002, "10280": 0.001}
        out, short = picks.leave_out_short_sellers(screen, totals, ScreenRules())
        self.assertEqual(short["left_out_count"], 6)
        self.assertEqual([r["code"] for r in short["left_out_of_top"]], ["10000", "10020"])
        self.assertEqual(short["left_out_of_top"][0]["short_pct"], 5.0)
        codes = [r["code"] for r in out["candidates"]]
        self.assertEqual(len(codes), 20)
        self.assertNotIn("10000", codes)
        self.assertEqual(codes[-2:], ["10200", "10210"])  # the next in the screen's order fill the places
        body = picks.save(tempfile.mkdtemp(), "2026-12-17", out, short)
        self.assertEqual(body["short_filter"]["status"], "applied")
        self.assertEqual((len(body["pool"]), body["pool"][0]["code"]), (24, "10010"))  # all but the six left out
        self.assertEqual({k: body["pool"][0][k] for k in ("sector", "quality", "revision")},
                         dict(sector="S1", quality=0.5, revision=0.6))
        # The reserve continues the order after the 20, without the stocks left out (10250-10280).
        self.assertEqual([r["code"] for r in body["reserve"]], ["10220", "10230", "10240", "10290"])
        text = "\n".join(picks.lines(picks.section(body, set(), None, 5)))
        self.assertIn("元の1位 N10000（1000）：空売りの大口報告 計5.0%", text)

    def test_sector_cap_still_holds(self):
        from stockpilot.candidates import ScreenRules

        sectors = {"10000": "A", "10010": "A", "10020": "A", "10030": "A"}
        out, _ = picks.leave_out_short_sellers(self.ranked(30, sectors), {"10000": 0.05}, ScreenRules())
        self.assertEqual([r["code"] for r in out["candidates"]][:2], ["10010", "10020"])
        self.assertNotIn("10030", [r["code"] for r in out["candidates"]])

    def test_missing_filter_is_shown(self):
        body = picks.save(tempfile.mkdtemp(), "2026-12-17", self.ranked(25),
                          dict(rule="mini-swing-v2", status="missing", reason="HTTP 403"))
        text = "\n".join(picks.lines(picks.section(body, set(), None, 5)))
        self.assertIn("外す処理ができなかった（HTTP 403）", text)

    def test_totals_use_reports_before_the_day(self):
        from datetime import date

        class Source:
            def __init__(self):
                self.asked = []

            def records(self, path, params):
                self.asked.append(params["disc_date"])
                day = params["disc_date"]
                return [dict(Code="10000", SSName="X", FundName="-", DICName="-", DiscDate=day, CalcDate=day,
                             ShrtPosToSO="0.01" if day == "2026-12-16" else "0.02")]

        source = Source()
        sessions = [date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17)]
        totals = picks.short_totals(source, sessions, date(2026, 12, 17), cache_root=tempfile.mkdtemp())
        self.assertEqual(source.asked, ["2026-12-15", "2026-12-16"])  # the day's own 18:00 release is not used
        self.assertAlmostEqual(totals["10000"], 0.01)  # the holder's latest report
