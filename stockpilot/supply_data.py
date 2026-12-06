"""Local cache of J-Quants datasets that are published per date, for replays over every TSE issue.

One request per session and dataset (all issues at once). Files are written once and never refreshed, so a replay
reads the same bytes every time. A session with no rows (weekly margin balances before 2026-09-25 exist only for
the last session of a week) is saved as an empty list so it is not requested again.

Values are kept as J-Quants sent them (numbers as strings, never rounded); ``stockpilot.supply`` and the replay
decide when each row became public.
"""

from datetime import date
import gzip
import json
from pathlib import Path

from .swing_data import _retry

DATED = {  # name: (endpoint, date parameter). Margin balances, short selling and sector masters need Standard.
    "margin": ("/markets/margin-interest", "date"),
    "short_ratio": ("/markets/short-ratio", "date"),
    "short_positions": ("/markets/short-sale-report", "disc_date"),
    "fins_summary": ("/fins/summary", "date"),
}


def _plain(value):
    return str(value)


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, separators=(",", ":"), default=_plain)
    temporary.replace(path)


def path_for(root, kind, day):
    return Path(root) / kind / f"{day}.json.gz"


def read(root, kind, day):
    """Rows saved for one session, or None when that session was never fetched."""
    path = path_for(root, kind, day)
    if not path.exists():
        return None
    with gzip.open(path, "rt", encoding="utf-8") as src:
        return json.load(src)


def fetch(source, root, sessions, kinds=tuple(DATED), log=print):
    """Save every missing (dataset, session) pair, plus one sector master per month. Returns requests made."""
    root = Path(root)
    made = 0
    months = {}
    for day in sessions:
        months.setdefault((day.year, day.month), day)
    for first in months.values():
        path = root / "sector33" / f"{first:%Y-%m}.json.gz"
        if path.exists():
            continue
        rows = _retry(lambda: list(source.records("/equities/master", {"date": str(first)})))
        _write(path, {r["Code"]: r.get("S33") for r in rows})
        made += 1
    for kind in kinds:
        endpoint, parameter = DATED[kind]
        for n, day in enumerate(sessions):
            path = path_for(root, kind, day)
            if path.exists():
                continue
            _write(path, _retry(lambda: list(source.records(endpoint, {parameter: str(day)}))))
            made += 1
            if n % 100 == 0:
                log(f"{kind} {day} ({n + 1}/{len(sessions)})")
    return made


def sessions_from(cache_root, start=None, end=None):
    """Trading sessions known to the daily-bar cache (``data/swing/sessions.json``)."""
    days = [date.fromisoformat(d) for d in json.loads((Path(cache_root) / "sessions.json").read_text())]
    return [d for d in days if (start is None or d >= start) and (end is None or d <= end)]
