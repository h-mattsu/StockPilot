"""The results date a company has announced (J-Quants ``/fins/earnings-date``), in place of the estimate.

Each row carries the day it was published (``PubDate``), so a past evening can be replayed with what was known then.
A company moves a date by publishing the same quarter again: the latest publication counts.
"""

from bisect import bisect_left
from datetime import date, timedelta

PATH = "/fins/earnings-date"
SAME_QUARTER = 180  # days: the same quarter's name this close together is one set of results, moved
EARLIER_QUARTER = 45  # days: an estimate this much before the announced date is of a quarter not announced yet
AHEAD = 30


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def upcoming(rows, day):
    """The next results date on or after ``day`` among the ``rows`` of one company published by ``day``, or None."""
    latest = []  # [quarter, date] with later publications replacing earlier ones
    for published, r in sorted(((p, r) for r in rows if (p := _day(r.get("PubDate"))) and p <= day), key=lambda x: x[0]):
        when = _day(r.get("SchDate"))
        if when is None:
            continue
        latest = [x for x in latest if x[0] != r.get("FQName") or abs((x[1] - when).days) > SAME_QUARTER]
        latest.append([r.get("FQName"), when])
    return min((when for _, when in latest if when >= day), default=None)


def combine(estimate, announced, day, sessions=()):
    """The estimate (``valuation.next_earnings``) with the announced date put in its place.

    ``sessions_until`` counts the trading days after ``day`` up to the results (0: today, 1: the next session)."""
    guess = (estimate or {}).get("estimated_date")
    if announced is None or (guess is not None and day <= guess < announced - timedelta(days=EARLIER_QUARTER)):
        return estimate
    ahead = sorted(d for d in sessions if d > day)
    until = 0 if announced <= day else bisect_left(ahead, announced) + 1 if ahead and announced <= ahead[-1] else None
    return dict(estimate or {}, estimated_date=announced, basis="announced", sessions_until=until)


def in_plan(earnings, day, max_sessions):
    """Would the results come out while a purchase at the next session is held? None without a date.

    The announced date is counted in trading days; the estimate in weekdays with one day to spare."""
    from .watchlist import weekdays_between

    when = (earnings or {}).get("estimated_date")
    if when is None:
        return None
    if earnings.get("sessions_until") is not None:
        return earnings["sessions_until"] <= max_sessions
    return 0 <= weekdays_between(day, when) <= max_sessions + 1


def plan_flags(earnings, day, plan):
    """``earnings_in_plan`` (results while held: keeps the stock out of the buy candidates) and ``earnings_through``.

    A plan with ``through_earnings`` (held for months on purpose) keeps the results date on show as
    ``earnings_through`` and is not held back by it."""
    held = in_plan(earnings, day, plan["max_sessions"])
    if plan.get("through_earnings"):
        return dict(earnings_in_plan=False, earnings_through=held)
    return dict(earnings_in_plan=held)


class Dates:
    """The announced dates as known on ``day``, one request per company; the estimate stays when a request fails."""

    def __init__(self, source, day, log=print):
        self.source, self.day, self.log, self.known, self.sessions = source, day, log, {}, None

    def announced(self, code):
        if code not in self.known:
            try:
                self.known[code] = upcoming(list(self.source.records(PATH, {"code": code})), self.day)
            except Exception as err:  # noqa: BLE001 - the estimate is used instead
                self.log(f"{code} 決算発表の予定日を取得できない（推定日を使う）：{err}")
                self.known[code] = None
        return self.known[code]

    def apply(self, code, estimate):
        if self.sessions is None:
            try:
                calendar = self.source.calendar(self.day + timedelta(days=1), self.day + timedelta(days=AHEAD))
                self.sessions = [d for d, trading in calendar.items() if trading]
            except Exception as err:  # noqa: BLE001 - weekdays are counted instead
                self.log(f"取引日を取得できない（決算までの日数は平日で数える）：{err}")
                self.sessions = []
        return combine(estimate, self.announced(code), self.day, self.sessions)
