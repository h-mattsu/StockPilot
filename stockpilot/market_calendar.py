"""Scheduled events that can move the whole Tokyo market, counted in Tokyo sessions from a decision day.

Macro releases come from ``docs/market-events/events.json``, a list an AI agent keeps from the official
schedules (each row names its source). SQ days are derived from the exchange calendar. Every event is mapped to
the first Tokyo session whose prices can react to it:

- Tokyo events (BOJ decisions, national CPI, SQ) affect the session of their own date.
- New York events (FOMC, US CPI, payrolls) are released after the Tokyo close of their local date, so the first
  session after that date reacts.
"""

from datetime import date, timedelta
import json
from pathlib import Path

DEFAULT_EVENTS = Path(__file__).resolve().parent.parent / "docs/market-events/events.json"
HORIZON = 20
LOCAL = "Asia/Tokyo"
OVERSEAS = "America/New_York"


def load(path=DEFAULT_EVENTS):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    seen = set()
    for row in data["events"]:
        if row["id"] in seen or row["timezone"] not in (LOCAL, OVERSEAS) or not row["source"].startswith("https://"):
            raise ValueError(f"予定の行が不正です: {row.get('id')}")
        date.fromisoformat(row["date"])
        seen.add(row["id"])
    return data


def sq_days(sessions):
    """Second Friday of each month, moved to the previous session when the exchange is closed."""
    trading = set(sessions)
    months = sorted({(d.year, d.month) for d in sessions})
    out = []
    for year, month in months:
        first = date(year, month, 1)
        friday = first + timedelta(days=(4 - first.weekday()) % 7 + 7)
        day = friday
        while day not in trading and day >= first:
            day -= timedelta(days=1)
        if day in trading:
            major = month in (3, 6, 9, 12)
            out.append(dict(id=f"sq-{day}", name="メジャーSQ" if major else "SQ", kind="major_sq" if major else "sq",
                            date=str(day), timezone=LOCAL, source="取引所カレンダーから算出（第2金曜日）"))
    return out


def first_session(event, sessions):
    day = date.fromisoformat(event["date"])
    later = [d for d in sessions if (d >= day if event["timezone"] == LOCAL else d > day)]
    return later[0] if later else None


def upcoming(day, sessions, data, horizon=HORIZON):
    """Events whose first reacting session falls within ``horizon`` sessions after ``day``.

    ``sessions`` are the trading days from ``day`` on, ``day`` included. ``sessions_until`` is 1 for the next
    session, which is also the session where a decision made after today's close is executed.
    """
    sessions = sorted(d for d in sessions if d >= day)
    if not sessions or sessions[0] != day:
        raise ValueError(f"{day} は取引日ではありません")
    window = sessions[:horizon + 1]
    rows = []
    for event in [*data["events"], *sq_days(sessions)]:
        reacting = first_session(event, sessions)
        if reacting is None or reacting not in window or reacting == day:
            continue
        rows.append(dict(event, first_session=str(reacting), sessions_until=window.index(reacting)))
    rows.sort(key=lambda r: (r["sessions_until"], r["id"]))
    unchecked = []
    if len(window) <= horizon:
        unchecked.append(f"取引日カレンダーが {window[-1]} までしかありません")
    end = window[-1].strftime("%Y-%m")
    for kind, through in sorted(data.get("coverage", {}).items()):
        if through < end:
            unchecked.append(f"{kind} の予定は {through} までしか確認していません")
    return dict(horizon_sessions=horizon, through=str(window[-1]), events=rows, unchecked=unchecked)


def announced_results(rows, day):
    """J-Quants' results calendar (companies with March or September year ends) by issue code.

    Only dates after ``day`` are kept: results already out are in the input's statements."""
    out = {}
    for row in rows:
        try:
            when = date.fromisoformat(row["Date"])
        except (KeyError, TypeError, ValueError):
            continue
        if when > day:
            out[str(row.get("Code"))] = dict(date=str(when), quarter=row.get("FQ"))
    return out


def earnings(prepared_input, sessions, horizon=HORIZON, announced=None):
    """Each issue's next results date counted in sessions.

    A date the company has announced (J-Quants' results calendar, ``announced``) replaces the estimate from the
    frozen input; the estimate is kept next to it so the two can be compared later."""
    day = date.fromisoformat(prepared_input["as_of"][:10])
    window = sorted(d for d in sessions if d >= day)[:horizon + 1]
    out = {}
    for code, row in prepared_input["symbols"].items():
        info = (row.get("fundamentals") or {}).get("earnings") or {}
        estimated = info.get("estimated_date")
        official = (announced or {}).get(code)
        if not estimated and not official:
            out[code] = dict(estimated_date=None, missing=info.get("missing") or ["決算日の推定なし"])
            continue
        when = date.fromisoformat(official["date"] if official else estimated)
        inside = [d for d in window if d >= when]
        out[code] = dict(estimated_date=estimated, basis=info.get("basis"),
                         sessions_until=window.index(inside[0]) if inside else None,
                         within_horizon=bool(inside))
        if official:
            out[code].update(announced_date=official["date"], announced_quarter=official["quarter"],
                             basis="announced")
    return out
