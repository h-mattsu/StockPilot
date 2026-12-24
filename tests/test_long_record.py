"""The long-term record against the TOPIX ETF: adding and selling, the returns (splits too), the page, the monthly run."""

from datetime import date
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from stockpilot import long_record as lr

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import daily_record as dr  # noqa: E402

D = date.fromisoformat


class Record(unittest.TestCase):
    def test_add_needs_a_reason_and_keeps_five_digits(self):
        record = dict(entries=[])
        with self.assertRaises(ValueError):
            lr.add(record, "8020", "兼松", D("2026-12-24"), 2600, 100, " ")
        e = lr.add(record, "8020", "兼松", D("2026-12-24"), 2600, 100, "安くて配当が多い")
        self.assertEqual((e["code"], e["shares"]), ("80200", 100))

    def test_sell_closes_the_oldest_open_entry(self):
        record = dict(entries=[])
        lr.add(record, "8020", "兼松", D("2026-01-05"), 2000, 100, "a")
        lr.add(record, "8020", "兼松", D("2026-02-02"), 2100, 100, "b")
        lr.sell(record, "80200", D("2026-03-02"), 2300)
        self.assertEqual([e.get("sold_price") for e in record["entries"]], [2300.0, None])
        with self.assertRaises(ValueError):
            lr.sell(record, "8020", D("2026-01-01"), 2300)


class Result(unittest.TestCase):
    MARKET = [(D("2026-01-05"), 100.0, 100.0), (D("2026-06-30"), 110.0, 110.0)]

    def test_open_entry_against_the_market(self):
        series = [(D("2026-01-05"), 1000.0, 1000.0), (D("2026-06-30"), 1200.0, 1200.0)]
        own, mkt, end = lr.result(dict(day="2026-01-05", price=990.0), series, self.MARKET, D("2026-06-30"))
        self.assertAlmostEqual(own, 1000 / 990 * 1.2 - 1)
        self.assertAlmostEqual(mkt, 0.10)
        self.assertEqual(end, D("2026-06-30"))

    def test_a_split_after_buying(self):
        # bought at 2,000 raw; a 2-for-1 split; the adjusted closes are on today's (split) scale
        series = [(D("2026-01-05"), 1000.0, 2000.0), (D("2026-06-30"), 1100.0, 1100.0)]
        own, _, _ = lr.result(dict(day="2026-01-05", price=2000.0), series, self.MARKET, D("2026-06-30"))
        self.assertAlmostEqual(own, 0.10)
        sold = dict(day="2026-01-05", price=2000.0, sold_day="2026-06-30", sold_price=1100.0)
        self.assertAlmostEqual(lr.result(sold, series, self.MARKET, D("2026-06-30"))[0], 0.10)

    def test_no_bars_yet(self):
        self.assertIsNone(lr.result(dict(day="2026-07-01", price=1.0), self.MARKET, self.MARKET, D("2026-06-30")))


class Page(unittest.TestCase):
    def test_rows_and_candidates(self):
        record = dict(entries=[dict(code="80200", name="兼松", day="2026-01-05", price=2000.0, shares=100,
                                    reason="安くて配当が多い")])
        cands = dict(day="2026-12-23", rule="R", passed=5, rows=[dict(
            code="19650", name="テクノ菱和", sector="建設業", price=1938.0, per=10.1, pbr=1.73, yield_pct=9.1,
            roe_pct=17.8, equity_pct=66, op_forecast_pct=1.5, ret_12m_pct=-7.3)])
        text = lr.page(record, [(0.2, 0.1, D("2026-06-30"))], D("2026-06-30"), cands)
        self.assertIn("| 兼松（8020） | 2026-01-05・2,000円 | 100 | 06/30 | +20.0% | +10.0% | +10.0% | 安くて配当が多い |", text)
        self.assertIn("1306 に勝っている記録：1／1", text)
        self.assertIn("| テクノ菱和（1965） | 建設業 | — | — | — | 1,938円 | 193,800円 | 10.1倍 | 1.73倍 | 9.1%（特別配当かも） | — |", text)
        cands["rows"][0].update(cap_oku=1193, payout_pct=92, shape="日↑週↓ 反発の初期", growth=True)
        cands.update(trend=[], shapes={"日↑週↓": 1})
        text = lr.page(record, [None], D("2026-06-30"), cands)
        self.assertIn("| テクノ菱和（1965） | 建設業 | 日↑週↓ 反発の初期 | プラス | 1,193億円 | 1,938円 |", text)
        self.assertIn("日↑週↑ 0・日↑週↓ 1・日↓週↑ 0・日↓週↓ 0。", text)
        self.assertIn("今は当てはまる銘柄がない。", text)
        cands["trend"] = [dict(cands["rows"][0], shape="日↑週↑ 上昇")]
        self.assertIn("| テクノ菱和（1965） | 建設業 | 1,938円 | 193,800円 | 10.1倍 | 9.1% |", lr.page(record, [None], D("2026-06-30"), cands))
        self.assertIn("| 入っている |", lr.page(record, [None], D("2026-06-30"), cands))

    def test_empty(self):
        self.assertIn("まだ記録はありません", lr.page(dict(entries=[]), [], D("2026-12-24")))

    def test_make_without_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = lr.make(D("2026-12-24"), Path(tmp) / "none.json", tmp)
            self.assertIn("まだ記録はありません", path.read_text(encoding="utf-8"))


class DailyRun(unittest.TestCase):
    def test_once_a_month_when_the_doc_has_the_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with mock.patch.object(dr, "WATCH", folder), mock.patch.object(dr, "cli") as cli:
                (folder / "doc.json").write_text("{}")
                dr.check_long_record(D("2027-01-05"))
                cli.assert_not_called()
                (folder / "doc.json").write_text('{"long_node": "x"}')
                (folder / "published-long.json").write_text(json.dumps(dict(day="2027-01-04")))
                dr.check_long_record(D("2027-01-05"))
                cli.assert_not_called()
                dr.check_long_record(D("2027-02-01"))
                cli.assert_called_once_with("long-record", "report", "--date", "2027-02-01", "--publish")


if __name__ == "__main__":
    unittest.main()
