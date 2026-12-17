import gzip
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

from stockpilot import watch_market as wm


def us(sp, nasdaq, vix):
    row = lambda label, change, value=100.0: dict(label=label, date="2026-12-17", value=value, source="Cboe",
                                                  change_1_obs_pct=change)
    return dict(SP500=row("S&P 500", sp), NASDAQCOM=row("NASDAQ総合 終値", nasdaq), VIXCLS=row("VIX", 0.0, vix))


ROWS = [dict(code="50190", name="出光興産"), dict(code="83580", name="スルガ銀行"), dict(code="90690", name="センコー")]
SECTORS = {"50190": "3300", "83580": "7050", "90690": "5050"}
LABEL = lambda r: f"{r['name']}（{r['code'][:4]}）"
MARKET = dict(events=[dict(name="日銀 金融政策決定会合", kind="boj", date="2026-12-18", first_session="2026-12-18",
                           sessions_until=1)], us=us(1.2, 1.5, 23.8))


class WatchMarketTest(TestCase):
    def test_before_the_morning_check(self):
        text = "\n".join(wm.lines(MARKET, None, ROWS, SECTORS.get, LABEL))
        self.assertIn("**日銀 金融政策決定会合**（12/18）：結果は昼ごろ", text)
        self.assertIn("注文はこれを見てから置く", text)
        self.assertIn("| 原油 | 1.出光興産（5019） |", text)
        self.assertIn("| 日銀の利上げ（上がると得をしやすい） | 2.スルガ銀行（8358） |", text)
        self.assertTrue(text.index("| 国内中心") > text.index("| 原油"))

    def test_big_drop_marked(self):
        pre = dict(checked_at="2026-12-18T07:30:00+09:00", us=us(-2.3, -3.1, 31.0), stale=[])
        text = "\n".join(wm.lines(MARKET, pre, ROWS, SECTORS.get, LABEL))
        self.assertIn("前夜の米国（07:30 時点）", text)
        self.assertIn("**大きく下げた**（S&P 500 -2.30%、NASDAQ総合 -3.10%、VIX 31.0）", text)
        calm = dict(pre, us=us(-1.0, -1.5, 25.0))
        self.assertIn("大きな下げはない", "\n".join(wm.lines(MARKET, calm, ROWS, SECTORS.get, LABEL)))

    def test_next_preopen_and_sectors(self):
        root = Path(tempfile.mkdtemp())
        self.assertIsNone(wm.next_preopen(root, date(2026, 12, 17)))
        (root / "2026-12-17-preopen.json").write_text(json.dumps(dict(date="2026-12-17")))
        self.assertIsNone(wm.next_preopen(root, date(2026, 12, 17)))
        (root / "2026-12-18-preopen.json").write_text(json.dumps(dict(date="2026-12-18")))
        self.assertEqual(wm.next_preopen(root, date(2026, 12, 17))["date"], "2026-12-18")
        (root / "sector33").mkdir()
        for month, value in (("2026-11", "1"), ("2026-12", "2"), ("2027-01", "3")):
            with gzip.open(root / "sector33" / f"{month}.json.gz", "wt") as out:
                json.dump({"50190": value}, out)
        self.assertEqual(wm.sectors(root, date(2026, 12, 17)), {"50190": "2"})
        self.assertEqual(wm.exposure(None), "業種が分からない")
