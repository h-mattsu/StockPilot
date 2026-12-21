from datetime import date, datetime
from unittest import TestCase

from stockpilot import held_today as ht
from stockpilot.holdings import Position

SESSIONS = [date(2026, 12, d) for d in (18, 21, 22, 23, 24)]
CSV_DAY = date(2026, 12, 19)


def position(bought=date(2026, 12, 18), **plan):
    return Position.from_json(dict(code="80200", name="兼松", shares=100, bought_on=str(bought), price="2548",
                                   plan=dict(dict(target_pct=0.5, stop_pct=-5.0, max_sessions=3, target_limit=True, stop_order=True,
                                                  exit_close=True), **plan)))


def sell(limit=2624.0, stop=2420.0, expires=date(2026, 12, 22), condition="本日中", live=True):
    return dict(code="8020", side="sell", live=live, expires=expires, condition=condition, limit_yen=limit, stop=stop is not None,
                stop_yen=stop, ordered=100, filled=0 if live else 100, at=datetime(2026, 12, 18, 10, 0))


def text(today, orders=(), p=None, csv_day=CSV_DAY):
    return "\n".join(ht.lines(ht.cards([p or position()], today, SESSIONS, list(orders), csv_day), today))


class HeldTodayTest(TestCase):
    def test_the_deadline_is_counted_from_the_purchase(self):
        self.assertEqual(ht.deadline(position(), SESSIONS, date(2026, 12, 21)), (2, date(2026, 12, 22)))
        self.assertEqual(ht.deadline(position(date(2026, 12, 21)), SESSIONS, date(2026, 12, 21)), (1, date(2026, 12, 23)))
        self.assertEqual(ht.deadline(position(), SESSIONS[1:], date(2026, 12, 21)), (None, None))  # purchase day not covered

    def test_plan_and_csv_orders_are_kept_apart(self):
        shown = text(date(2026, 12, 21), [sell()])
        self.assertIn("12/21（月）は2営業日目・期限 **12/22（火）の引け**", shown)
        self.assertIn("利確 2,560.7円（+0.5%）／損切り 2,420.6円（−5%）", shown)
        self.assertIn("12/19取得のCSV）** 利確の指値 2,624円／2,420円以下で成行、100株、12/22（火）まで。**今も有効かは未確認**", shown)
        self.assertIn("**計画と注文が違う** 利確（計画 2,560.7円、注文 2,624円）。", shown)  # the stop differs by a tick only
        self.assertIn("**期限の引成** 未手配", shown)

    def test_deadline_day_without_an_order_for_the_close(self):
        shown = text(date(2026, 12, 22), [sell()])
        self.assertIn("**次にすること** **今日が期限。** 引けで売る注文（引成）が未手配", shown)
        placed = text(date(2026, 12, 22), [sell(limit=None, stop=None, condition="引成")])
        self.assertNotIn("未手配", placed)
        brief = ht.digest(ht.cards([position()], date(2026, 12, 22), SESSIONS, [sell()], CSV_DAY))
        self.assertIn("期限（12/22（火））が来ています。** **引けの売り注文が未手配", brief)
        self.assertIn("期限を過ぎています", text(date(2026, 12, 23), [sell()]))

    def test_only_the_whole_quantity_at_market_on_the_deadline_counts(self):
        today = date(2026, 12, 22)
        close = sell(limit=None, stop=None, condition="引成")
        for order in (dict(close, ordered=10), dict(close, filled=10), dict(close, condition="引指", limit_yen=2700),
                      dict(close, expires=None), dict(close, expires=date(2026, 12, 23))):
            self.assertIn("未手配", text(today, [order]))
        self.assertNotIn("未手配", text(today, [dict(close, ordered=60), dict(close, ordered=40)]))
        cards = ht.cards([position(), position()], today, SESSIONS, [close], CSV_DAY)
        self.assertTrue(all("未手配" in c["brief"] for c in cards))

    def test_expired_or_missing_orders_are_not_called_active(self):
        self.assertIn("出ている売り注文は見当たらない", text(date(2026, 12, 21), [sell(expires=date(2026, 12, 18))]))
        self.assertIn("注文CSVがなく、未確認", text(date(2026, 12, 21), csv_day=None))

    def test_sold_in_the_csv(self):
        buy = dict(sell(live=False), side="buy")
        self.assertIn("CSVでは売却済み", text(date(2026, 12, 21), [buy, sell(live=False)]))

    def test_due_first_and_short_forms(self):
        due, new = position(), position(date(2026, 12, 21))
        today = date(2026, 12, 22)
        found = ht.cards([new, due], today, SESSIONS, [], None)
        self.assertEqual([c["last"] for c in found], [date(2026, 12, 22), date(2026, 12, 23)])
        self.assertEqual(ht.notice(found), "兼松（8020）は今日までに売る・兼松（8020）は期限12/23（水）")
        self.assertNotIn("*", "".join(ht.tasks(found, today)))
        self.assertIn("保有中の個別株はありません", "\n".join(ht.lines([], today)))
