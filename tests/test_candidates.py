from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase

from stockpilot.candidates import ScreenRules, backtest, lookup, percentile_ranks, screen_candidates
from stockpilot.market import Issue, PriceSnapshot, Valuation

D = Decimal
DAY = date(2026, 12, 1)
RULES = ScreenRules(min_turnover_yen=D(100), max_lot_cost_yen=D(200_000), top=2, max_per_sector=1)


def snap(close, turnover=D(1000), adjusted=None):
    return PriceSnapshot(D(close), D(adjusted if adjusted is not None else close), turnover, D(close))


def valuation(forward_eps, forward_per, roe="0.1"):
    return Valuation(None, D(forward_eps), None, D(forward_per) if forward_per is not None else None,
                     D(1), None, D(roe), D(1000))


def universe(today, past, values, old_values):
    """``past`` prices the 20/60/120-session lookbacks; 5 sessions ago equals ``today``."""
    snapshots = {0: today}
    for k in (20, 60, 120):
        snapshots[k] = {c: snap(p) for c, p in past.items()}
    snapshots[5] = {c: s for c, s in today.items() if c in past}  # momentum ends 5 sessions ago
    return snapshots, {0: values, 60: old_values}


class CandidateScreenTest(TestCase):
    def test_ranks_ties_and_missing_values(self):
        self.assertEqual(percentile_ranks({"a": 1, "b": 1, "c": 3, "d": None}), {"a": 0.25, "b": 0.25, "c": 1.0})

    def test_exclusions_are_counted_by_reason(self):
        issues = {c: Issue(c, True, "S1") for c in ("CHEAP", "DEAR", "LOSS", "THIN", "NEW")}
        issues["ETF"] = Issue("ETF", False)
        today = {"CHEAP": snap(1000), "DEAR": snap(5000), "LOSS": snap(1000), "THIN": snap(1000, D(1)),
                 "NEW": snap(1000)}
        past = {"CHEAP": 900, "DEAR": 900, "LOSS": 900, "THIN": 900}
        values = {"CHEAP": valuation(100, 10), "DEAR": valuation(100, 10), "LOSS": valuation(-5, None),
                  "THIN": valuation(100, 10), "NEW": valuation(100, 10)}
        snapshots, valuations = universe(today, past, values, values)
        snapshots[0]["THIN"] = snap(1000, D(1))
        for k in (5, 20, 60):
            snapshots[k]["THIN"] = snap(900, D(1))
        snapshots[5].pop("NEW", None)
        result = screen_candidates(DAY, issues, snapshots, valuations, RULES)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([c["code"] for c in result["candidates"]], ["CHEAP"])
        self.assertEqual(result["excluded"], {"1単元が予算超過": 1, "会社予想ベースの利益なし": 1,
                                              "売買代金不足": 1, "価格履歴不足": 1})

    def test_equal_weight_score_and_sector_cap(self):
        issues = {"A": Issue("A", True, "S1"), "B": Issue("B", True, "S1"), "C": Issue("C", True, "S2")}
        today = {c: snap(1000) for c in issues}
        past = {"A": 500, "B": 600, "C": 900}               # momentum: A > B > C
        values = {"A": valuation(110, 10, "0.2"), "B": valuation(110, 10, "0.2"), "C": valuation(90, 20, "0.05")}
        old = {"A": valuation(100, 10), "B": valuation(100, 10), "C": valuation(100, 20)}
        snapshots, valuations = universe(today, past, values, old)
        result = screen_candidates(DAY, issues, snapshots, valuations, RULES)
        # B ranks second overall but the sector cap of 1 leaves room for C.
        self.assertEqual([c["code"] for c in result["candidates"]], ["A", "C"])
        top = result["candidates"][0]
        self.assertEqual(top["ranks"]["momentum"], 1.0)
        self.assertAlmostEqual(top["raw"]["revision"], 0.1)
        self.assertEqual(result["eligible"], 3)

    def test_missing_revision_is_neutral_and_flagged(self):
        issues = {"A": Issue("A", True, "S1"), "B": Issue("B", True, "S2")}
        today = {c: snap(1000) for c in issues}
        snapshots, valuations = universe(today, {"A": 900, "B": 900}, {c: valuation(100, 10) for c in issues},
                                         {"A": valuation(100, 10)})
        result = screen_candidates(DAY, issues, snapshots, valuations, RULES)
        row = next(c for c in result["candidates"] if c["code"] == "B")
        self.assertEqual(row["missing"], ["revision"])
        self.assertEqual(row["ranks"]["revision"], 0.5)

    def test_empty_day_is_not_reported_as_zero_candidates(self):
        result = screen_candidates(DAY, {}, {0: {}}, {0: {}}, RULES)
        self.assertEqual(result["status"], "insufficient_data")

    def test_backtest_buys_next_open_and_compares_with_eligible_and_topix(self):
        sessions = [date(2026, 1, 1) + timedelta(days=i) for i in range(150)]
        issues = {"A": Issue("A", True, "S1"), "B": Issue("B", True, "S2")}

        class Source:
            def calendar(self, start, end):
                return {d: True for d in sessions if start <= d <= end}

            def issues(self, day):
                return issues

            def valuations(self, day):
                return {"A": valuation(100, 10, "0.3"), "B": valuation(100, 20, "0.01")}

            def price_snapshot(self, day):
                i = sessions.index(day)
                # A doubles between the entry open (session 131) and the 20-session exit; B is flat.
                a = 100 if i <= 131 else 200
                return {"A": snap(a, D(1000)), "B": snap(100, D(1000)), "13060": snap(100)}

        rules = ScreenRules(min_turnover_yen=D(1), max_lot_cost_yen=None, top=1)
        report = backtest(Source(), sessions[130], sessions[130], rules, horizons=(5,), fee_bps=0)
        row = report["rows"][0]
        self.assertEqual(row["picks"], ["A"])
        self.assertEqual(row["5"], dict(picks_pct=100.0, eligible_pct=50.0, topix_pct=0.0, missing_exit=0))


class MarketScopeTest(TestCase):
    def test_standard_market_joins_only_when_requested(self):
        issues = {"P": Issue("P", True, "S1", "0111", True), "S": Issue("S", False, "S2", "0112", True),
                  "G": Issue("G", False, "S3", "0113", True), "F": Issue("F", False, "S4", "0112", False)}
        today = {c: snap(1000) for c in issues}
        snapshots, values = universe(today, {c: 900 for c in issues},
                                     {c: valuation(100, 10) for c in issues}, {c: valuation(90, 10) for c in issues})
        prime = screen_candidates(DAY, issues, snapshots, values, RULES)
        self.assertEqual(prime["eligible_codes"], ["P"])
        self.assertNotIn("markets", RULES.to_json())  # v1 ledgers keep their saved rules
        wide = ScreenRules(min_turnover_yen=D(100), max_lot_cost_yen=D(200_000), markets=("0111", "0112"))
        both = screen_candidates(DAY, issues, snapshots, values, wide)
        self.assertEqual(both["eligible_codes"], ["P", "S"])
        self.assertEqual(wide.to_json()["markets"], ["0111", "0112"])

    def test_lookup_reports_place_or_reason(self):
        issues = {"10": Issue("A", True, "S1"), "20": Issue("B", True, "S2"), "30": Issue("C", True, "S3")}
        today = {"10": snap(1000), "20": snap(1000), "30": snap(3000)}
        snapshots, values = universe(today, {c: 900 for c in issues},
                                     {"10": valuation(100, 10), "20": valuation(100, 5), "30": valuation(100, 10)},
                                     {c: valuation(90, 10) for c in issues})
        result = screen_candidates(DAY, issues, snapshots, values, RULES)
        found = lookup(result, ["2", "3", "9"])
        self.assertEqual((found["2"]["place"], found["2"]["of"]), (1, 2))
        self.assertEqual(found["3"]["excluded"], "1単元が予算超過")
        self.assertIn("対象市場", found["9"]["excluded"])
