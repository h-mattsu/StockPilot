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
        text = "\n".join(wm.lines(MARKET, None, date(2026, 12, 18)))
        self.assertIn("**日銀 金融政策決定会合（12/18）**　結果は昼ごろ", text)
        self.assertIn("**米国現地の対象日** 2026-12-17", text)
        self.assertIn("朝7:00 JSTに確認開始", text)
        self.assertIn("| S&P 500 | — | — | 確認待ち |", text)
        self.assertEqual(text.count("| 確認待ち |"), 5)

    def test_measured_table(self):
        measured = dict(first="2017-01-05", last="2026-12-17", big_drop_pct=-2.0,
                        market={"≤-2%": dict(days=87, gap_pct=-1.68, intraday_pct=0.4, intraday_up_pct=63)},
                        sectors={"3300": dict(name="石油・石炭", gap_per_pct=0.48,
                                              after_drop=dict(gap_pct=-1.78, intraday_pct=0.32)),
                                 "7050": dict(name="銀行", gap_per_pct=0.49, after_drop=None),
                                 "5050": dict(name="陸運", gap_per_pct=0.29,
                                              after_drop=dict(gap_pct=-1.08, intraday_pct=0.35))})
        text = "\n".join(wm.sensitivity(measured, ROWS, SECTORS.get, LABEL))
        self.assertIn("| 石油・石炭 | 0.48% | -1.8%／+0.3% | 1.出光興産（5019） |", text)
        self.assertIn("| 銀行 | 0.49% | — | 2.スルガ銀行（8358） |", text)
        self.assertTrue(text.index("| 銀行") < text.index("| 石油") < text.index("| 陸運"))
        self.assertIn("（87日）は寄付きが平均 -1.68% で始まり", text)

    def test_crash_needs_last_nights_value(self):
        pre = dict(checked_at="2026-12-18T07:30:00+09:00", us=us(-3.0, -2.0, 25.0), expected_us_session="2026-12-17")
        self.assertEqual(wm.crash(pre), -3.0)
        self.assertIsNone(wm.crash(dict(pre, us=us(-2.9, -5.0, 40.0))))
        self.assertIsNone(wm.crash(dict(pre, expected_us_session="2026-12-18")))
        self.assertIsNone(wm.crash(None))
        self.assertIsNone(wm.crash(dict(pre, us={})))

    def test_surge_needs_last_nights_value(self):
        pre = dict(checked_at="2026-12-18T07:30:00+09:00", us=us(3.0, 2.0, 15.0), expected_us_session="2026-12-17")
        self.assertEqual(wm.surge(pre), 3.0)
        self.assertIsNone(wm.crash(pre))
        self.assertIsNone(wm.surge(dict(pre, us=us(2.9, 5.0, 15.0))))
        self.assertIsNone(wm.surge(dict(pre, us=us(-3.0, -2.0, 25.0))))
        self.assertIsNone(wm.surge(dict(pre, expected_us_session="2026-12-18")))
        self.assertIsNone(wm.surge(None))

    def test_big_drop_marked(self):
        pre = dict(checked_at="2026-12-18T07:30:00+09:00", us=us(-2.3, -3.1, 31.0), stale=[])
        text = "\n".join(wm.lines(MARKET, pre))
        self.assertIn("07:30 JST時点・3/5指標を確認", text)
        self.assertIn("基準に該当（S&P 500 -2.30%、NASDAQ総合 -3.10%、VIX 31.0）", text)
        calm = dict(pre, us=us(-1.0, -1.5, 25.0))
        self.assertIn("基準に該当なし", "\n".join(wm.lines(MARKET, calm)))
        old = dict(pre, us={k: dict(v, date="2026-12-16") for k, v in pre["us"].items()},
                   expected_us_session="2026-12-17", stale=["S&P 500", "NASDAQ総合", "VIX"])
        text = "\n".join(wm.lines(MARKET, old))
        self.assertIn("旧値（12/16）", text)
        self.assertIn("**急変の目安** 未確認", text)
        self.assertNotIn("基準に該当", text)

    def test_editions_keep_five_market_rows_and_distinguish_sources(self):
        quotes = us(1.17, 1.48, 23.77)
        quotes["SP500"].update(value=6974.08, source="apnews.com", source_url="https://apnews.com/article/example")
        quotes["DEXJPUS"] = dict(label="ドル円", date="2026-12-17", value=162.12, change_1_obs_pct=None,
                               observed_at="2026-12-18T06:20:00+09:00", source="reuters.com",
                               source_url="https://www.reuters.com/example")
        pre = dict(checked_at="2026-12-18T07:00:00+09:00", expected_us_session="2026-12-17", us=quotes)
        evening, morning = wm.lines(MARKET, None, date(2026, 12, 18)), wm.lines(MARKET, pre)

        def table_labels(lines):
            return [line.split("|")[1].strip() for line in lines if line.startswith("|")][2:]

        self.assertEqual(table_labels(evening), table_labels(morning))
        self.assertEqual(table_labels(morning), ["S&P 500", "NASDAQ総合", "NYダウ", "VIX", "ドル円"])
        self.assertIn("| S&P 500 | 6,974.08 | +1.17% | 確認済み・[apnews.com](<https://apnews.com/article/example>) |", morning)
        self.assertIn("| NYダウ | — | — | 未確認 |", morning)
        self.assertIn("参考値 12/18 06:20 JST", "\n".join(morning))

    def test_evening_page_made_after_the_us_close(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        rows = dict(SP500=dict(label="S&P 500", date="2026-12-18", value=7301.33, source="Cboe", change_1_obs_pct=-3.2),
                    VIXCLS=dict(label="VIX", date="2026-12-18", value=31.0, source="Cboe", change_1_obs_pct=40.0))
        before = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)   # 16:00 in New York: not closed
        after = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)     # Saturday 15:00 JST
        with patch("stockpilot.market_view.us_markets", return_value=(rows, [])) as read:
            self.assertIsNone(wm.overnight(object(), date(2026, 12, 21), before))
            read.assert_not_called()
            early = wm.overnight(object(), date(2026, 12, 21), after)
        self.assertEqual(early["expected_us_session"], "2026-12-18")
        text = "\n".join(wm.lines(MARKET, None, date(2026, 12, 21), early))
        self.assertIn("| S&P 500 | 7,301.33 | -3.20% | 確認済み・Cboe |", text)
        self.assertIn("夕方版の作り直し時。朝7:00の確認で取り直す", text)
        self.assertIn("基準に該当（S&P 500 -3.20%、VIX 31.0）", text)
        self.assertIn("朝版に「米国急落の朝の指値」を出す", text)
        self.assertIn("| NASDAQ総合 | — | — | 確認待ち |", text)
        with patch("stockpilot.market_view.us_markets", side_effect=OSError("down")):
            self.assertIsNone(wm.overnight(object(), date(2026, 12, 21), after))

    def test_next_preopen_and_sectors(self):
        root = Path(tempfile.mkdtemp())
        self.assertIsNone(wm.next_preopen(root, date(2026, 12, 17)))
        (root / "2026-12-17-preopen.json").write_text(json.dumps(dict(date="2026-12-17")))
        self.assertIsNone(wm.next_preopen(root, date(2026, 12, 17)))
        (root / "2026-12-18-preopen.json").write_text(json.dumps(dict(date="2026-12-18", previous_session="2026-12-17")))
        self.assertEqual(wm.next_preopen(root, date(2026, 12, 17))["date"], "2026-12-18")
        self.assertIsNone(wm.next_preopen(root, date(2026, 12, 16)))  # a later morning is not this page's
        (root / "sector33").mkdir()
        for month, value in (("2026-11", "1"), ("2026-12", "2"), ("2027-01", "3")):
            with gzip.open(root / "sector33" / f"{month}.json.gz", "wt") as out:
                json.dump({"50190": value}, out)
        self.assertEqual(wm.sectors(root, date(2026, 12, 17)), {"50190": "2"})
