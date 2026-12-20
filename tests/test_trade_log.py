import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

from stockpilot import trade_log as tl

HEADER = ("注文番号,アルゴ注文番号,繰越区分,状況,状況(逆指値),セット注文,注文日時,執行条件,注文期限,銘柄,銘柄コード・市場,取引,売買,口座,"
          "注文方法,アルゴ注文情報,逆指値条件,セット注文条件,信用区分(弁済期限),注文数量[株/口],約定数量[株/口],注文金額[円],"
          "（ポイント利用）,注文単価[円],約定単価[円],現在値[円],約定代金[円],手数料[円]")


def row(no, when, code, name, side, qty, filled, price, fee, status="約定", method="通常注文", stop="-"):
    values = [no, "", "", status, "-", "-", when, "本日中", "2026/12/17", name, f"{code} 東証(SOR)", "現物", side, "特定",
              method, "-", stop, "-", "-", str(qty), str(filled), "-", "-", "成行", price, "0", "0", str(fee)]
    return ",".join(f'"{v}"' for v in values)


class TradeLogTest(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def write(self, name, rows, encoding="cp932"):
        (self.dir / name).write_text("\n".join([HEADER, *rows]) + "\n", encoding=encoding)

    def test_average_cost_fees_and_kinds(self):
        self.write("stockorder(JP)_20261217.csv", [
            row("1", "12/17 09:00:00", "4506", "住友ファーマ", "買付", 100, 100, "1,780.0", 115),
            row("2", "12/17 09:30:00", "4506", "住友ファーマ", "買付", 100, 100, "1,770.0", 115),
            row("3", "12/17 10:00:00", "4506", "住友ファーマ", "売付", 100, 0, "-", 0, status="取消済（出来無）",
                stop="市場価格が1,700円以下なら成行に訂正"),
            row("4", "12/17 14:00:00", "4506", "住友ファーマ", "売付", 200, 200, "1,786.0", 275),
            row("5", "12/16 09:00:00", "1961", "三機工業", "買付", 40, 40, "2,600.0", 0, method="単元未満"),
            row("6", "12/17 13:00:00", "1961", "三機工業", "売付", 40, 40, "2,500.0", 0, method="単元未満"),
            row("7", "12/17 13:00:00", "7733", "オリンパス", "買付", 100, 100, "1,970.0", 115),
            row("8", "12/17 13:10:00", "6762", "ＴＤＫ", "買付", 100, 0, "-", 0, status="出来ず（出来無）"),
        ])
        result = tl.summary(self.dir, max_shares=100, max_yen=300000)
        pharma, sanki = sorted(result["trades"], key=lambda t: t["code"], reverse=True)
        self.assertEqual((pharma["gross_yen"], pharma["fee_yen"], pharma["net_yen"]), (2200, 505, 1695))
        self.assertEqual((pharma["kind"], pharma["stop_order"]), ("day", True))
        self.assertEqual((sanki["kind"], sanki["held_sessions"], sanki["net_yen"], sanki["odd_lot"]), ("carried", 1, -4000, True))
        self.assertEqual(result["all"]["n"], 2)
        self.assertIsNone(result["all"]["fee_share_pct"])  # no gain to compare the fees with
        self.assertEqual(result["open"], [dict(code="7733", name="オリンパス", shares=100, average=1970.0, since="2026-12-17")])
        self.assertEqual([t["code"] for t in result["over_limit"]], ["4506"])  # 200 shares
        self.assertEqual((result["buy_orders"], result["buy_filled"]), (5, 4))
        text = "\n".join(tl.lines(result))
        self.assertIn("住友ファーマ（4506）", text)
        self.assertIn("まだ 2回", text)

    def test_overlapping_files_newest_wins_and_year(self):
        waiting = row("9", "12/30 14:00:00", "6762", "ＴＤＫ", "買付", 100, 0, "-", 0, status="執行待ち")
        self.write("stockorder(JP)_20261230.csv", [waiting])
        self.write("stockorder(JP)_20270105.csv", [
            row("9", "12/30 14:00:00", "6762", "ＴＤＫ", "買付", 100, 100, "2,500.0", 0),
            row("1", "01/05 09:00:00", "6762", "ＴＤＫ", "売付", 100, 100, "2,550.0", 0)], encoding="utf-8-sig")
        result = tl.summary(self.dir)
        self.assertEqual(len(result["trades"]), 1)
        t = result["trades"][0]
        self.assertEqual((t["bought_at"].date(), t["sold_at"].date(), t["net_yen"]), (date(2026, 12, 30), date(2027, 1, 5), 5000))
        self.assertEqual(t["held_sessions"], 4)  # weekdays, holidays not removed

    def test_an_order_carried_over_keeps_its_fill_and_its_waiting_state(self):
        stop = "市場価格が2,420円以下なら成行に訂正"
        self.write("stockorder(JP)_20261219.csv", [
            row("3", "12/18 10:00:00", "8020", "兼松", "売付", 100, 0, "-", 0, status="執行待ち", stop=stop),
            row("3", "12/18 10:00:00", "8020", "兼松", "売付", 100, 0, "-", 0, status="出来ず（出来無）", stop=stop),
            row("4", "12/18 10:00:00", "6762", "ＴＤＫ", "買付", 200, 100, "2,500.0", 0, status="執行中"),
            row("4", "12/18 10:00:00", "6762", "ＴＤＫ", "買付", 200, 100, "2,480.0", 0),
            row("5", "12/18 10:00:00", "7733", "オリンパス", "買付", 100, 100, "1,970.0", 0),
            row("5", "12/18 10:00:00", "7733", "オリンパス", "買付", 100, 100, "1,970.0", 0)])
        orders = {o["number"]: o for o in tl.load(self.dir)[0]}
        self.assertEqual((orders["3"]["live"], orders["3"]["filled"], orders["3"]["stop_yen"]), (True, 0, 2420.0))
        self.assertEqual((orders["4"]["live"], orders["4"]["filled"], orders["4"]["price"]), (True, 200, 2490.0))
        self.assertEqual(orders["5"]["filled"], 100)  # the same fill told twice

    def test_sale_without_purchase_is_listed_apart(self):
        self.write("stockorder(JP)_20261217.csv", [row("1", "12/17 09:00:00", "2331", "ＡＬＳＯＫ", "売付", 10, 10, "1,490.0", 0)])
        result = tl.summary(self.dir)
        self.assertEqual(result["trades"], [])
        self.assertEqual(result["unmatched"][0]["code"], "2331")

    def test_pieces_sold_the_same_day_are_one_trade(self):
        self.write("stockorder(JP)_20261217.csv", [
            row("1", "12/15 09:00:00", "8154", "加賀電子", "買付", 30, 30, "5,000.0", 0, method="単元未満"),
            row("2", "12/17 13:40:00", "8154", "加賀電子", "売付", 29, 29, "5,100.0", 0, method="単元未満"),
            row("3", "12/17 13:53:00", "8154", "加賀電子", "売付", 1, 1, "5,130.0", 0, method="単元未満")])
        (t,) = tl.summary(self.dir)["trades"]
        self.assertEqual((t["shares"], t["net_yen"], t["sell_price"]), (30, 3030, 5101.0))
        self.assertEqual(t["return_pct"], 2.02)
