import json
import subprocess
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest import TestCase

from stockpilot import watch_page as wp
from stockpilot import watch_publish as pub


def bars(closes, low_gap=0.02):
    start = date(2026, 9, 1)
    return [(start + timedelta(days=i), c, c * 1.01, c * (1 - low_gap), c) for i, c in enumerate(closes)]


def row(code, status, close, conditions, earnings=False, cancel=()):
    return dict(code=code, name=f"N{code}", status=status, close=close, conditions=conditions, cancel=list(cancel),
                breaks=["業績予想の下方修正"], next_earnings="2027-02-05", earnings_in_plan=earnings, disclosures=[],
                plan=dict(target_pct=3.0, stop_pct=-5.0, max_sessions=3))


class WatchPageTest(TestCase):
    def test_ticks_and_fill_rates(self):
        self.assertEqual(wp.tick_floor(2561.5 * 0.99), 2535)
        self.assertEqual(wp.tick_floor(3567), 3565)  # 5-yen ticks above 3,000
        rates = wp.fill_rates(bars([100.0] * 61, low_gap=0.015))
        self.assertEqual((rates[0.01], rates[0.02]), (1.0, 0.0))

    def test_order_and_limits(self):
        report = dict(watchlist=dict(slots_free=3, entries=[
            row("10000", "wait", 1000.0, [dict(key="at_or_below", label="終値 960円以下", met=False)]),
            row("20000", "buy", 1000.0, [dict(key="above_sma", label="20日平均", met=True)]),
            row("30000", "buy", 1000.0, [dict(key="above_sma", label="20日平均", met=True)], earnings=True),
            row("40000", "held", 1000.0, []),
            row("50000", "wait", 1000.0, [dict(key="at_or_below", label="終値 990円以下", met=False)])]))
        entries = [dict(code="10000", buy=dict(at_or_below=960.0)), dict(code="50000", buy=dict(at_or_below=990.0))]
        history = {c: bars([1000.0] * 61, low_gap=0.015) for c in ("10000", "20000", "30000", "40000", "50000")}
        rows = wp.build(report, entries, history)
        self.assertEqual([r["code"] for r in rows], ["20000", "50000", "10000", "30000", "40000"])
        buy = rows[0]
        # Lows 1.5% under each close: -0.5% and -1% always filled, -2% never; the deepest at 40%+ is -1%.
        self.assertEqual((buy["pick"]["price"], buy["pick"]["fill_pct"]), (990, 100))
        self.assertEqual(buy["plan_prices"], (1019, 940))
        self.assertNotIn("own", rows[1]["pick"])  # -1% is 990, not above the user's 990
        self.assertTrue(rows[2]["pick"]["own"])  # never above the user's own price
        self.assertEqual(rows[2]["pick"]["price"], 960)
        text = "\n".join(wp.lines("2026-12-17", rows, 3))
        self.assertIn("買ってもいいのはN20000（2000）の1銘柄", text)
        self.assertIn("| 1 | N20000（2000） | **買ってもいい** | 1,000円 | **990円**（−1.0%） | 100%（60/60日） | 9.9万円 | "
                      "1,019円 | 940円 |", text)
        self.assertIn("| 3 | N10000（1000） | 待つ | 1,000円 | 960円・条件を満たしてから（−4.0%） |", text)
        self.assertIn("指値を置くのは空き枠の数（3）まで", text)
        self.assertIn("監視は5銘柄", text)

    def test_buyable_in_screen_order(self):
        met = [dict(key="above_sma", label="20日平均", met=True)]
        report = dict(watchlist=dict(slots_free=3, entries=[row(c, "buy", 1000.0, met) for c in ("10000", "20000", "30000")]))
        history = {c: bars([1000.0] * 61) for c in ("10000", "20000", "30000")}
        rows = wp.build(report, [], history, {"30000": 2, "10000": 25})
        self.assertEqual([r["code"] for r in rows], ["30000", "10000", "20000"])  # not in the screen: last

    def test_touching_the_limit_is_not_a_fill(self):
        # Lows exactly 1% under each close: the -1% limit (990) is touched, never gone through.
        rates = wp.fill_rates(bars([1000.0] * 61, low_gap=0.01))
        self.assertEqual((rates[0.005], rates[0.01]), (1.0, 0.0))

    def test_sell_deadline_and_lot_over_the_cap(self):
        from datetime import date

        report = dict(watchlist=dict(slots_free=1, rules=dict(max_yen=300000), entries=[
            row("10000", "buy", 3540.0, [dict(key="above_sma", label="20日平均", met=True)])]))
        rows = wp.build(report, [dict(code="10000", buy=dict(above_sma=20))],
                        {"10000": bars([3540.0] * 61, low_gap=0.015)})
        text = wp.lead("2026-12-17", rows, 1, [date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 22)])
        self.assertIn("12/18（金）に買うと、売りの期限は12/22（火）の引け", text)
        self.assertIn("（上限超え）", "\n".join(wp.body(rows)))

    def test_stamp_says_before_or_after_the_us_session(self):
        from datetime import datetime

        made = datetime(2026, 12, 17, 18, 5)
        self.assertIn("**作成 2026-12-17 18:05（米国の取引の前の版）**", wp.stamp(made))
        pre = dict(checked_at="2026-12-18T07:40:00+09:00", stale=[],
                   us=dict(SP500=dict(date="2026-12-17"), DEXJPUS=dict(date="2026-12-16")))
        text = wp.stamp(datetime(2026, 12, 18, 7, 41), pre)
        self.assertIn("**作成 2026-12-18 07:41（米国の取引の後の版）**：前夜の米国（12/17の終値、07:40 取得）を反映", text)
        late = dict(pre, stale=["ドル円"], expected_us_session="2026-12-17")
        self.assertIn("ドル円 は 12/17 の値がまだない", wp.stamp(made, late))

    def test_waiting_for_a_rise_still_has_a_limit(self):
        report = dict(watchlist=dict(slots_free=3, entries=[
            row("10000", "wait", 1000.0, [dict(key="above_sma", label="20日平均", met=False)])]))
        rows = wp.build(report, [dict(code="10000", buy=dict(above_sma=20))],
                        {"10000": bars([1000.0] * 61, low_gap=0.015)})
        self.assertIn("990円・条件を満たしてから", "\n".join(wp.body(rows)))


class PublishTest(TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        folder = self.repo / "data/watch"
        folder.mkdir(parents=True)
        (folder / "doc.json").write_text(json.dumps(dict(doc_id="d", node="n", url="u")))
        (folder / "2026-12-17-doc.md").write_text("本文")
        self.calls = []

    def runner(self, out):
        def run(args, **kwargs):
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 0, out, "")
        return run

    def test_copied_once(self):
        pub.claude_binary = lambda: "claude"
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=5")))
        self.assertTrue(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("PUBLISHED rev=6")))
        self.assertEqual(len(self.calls), 1)
        args = self.calls[0]
        self.assertIn("mcp__claude_ai_Claude_Docs__update", args)
        self.assertIn("Bash", args[args.index("--disallowedTools"):])
        self.assertIn("2026-12-17", args[2])

    def test_failure_is_retried(self):
        pub.claude_binary = lambda: "claude"
        self.assertFalse(pub.publish(self.repo, "2026-12-17", lambda m: None, self.runner("FAILED guard")))
        self.assertFalse((self.repo / "data/watch/published.json").exists())
