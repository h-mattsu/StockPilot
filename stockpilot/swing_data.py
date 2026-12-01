"""Local cache of every TSE issue's daily bars, monthly issue lists and TOPIX for swing-setup replays.

One request per session (all issues) keeps the download within a Light plan's rate limit. Files are written
once and never refreshed, so a replay reads the same bytes every time.
"""

from datetime import date
import json
from pathlib import Path
from time import sleep

from .market import MarketDataError

# TSE general markets. 0105 (TOKYO PRO Market) and 0109 (ETFs and others) are left out.
GENERAL_MARKETS = frozenset({"0101", "0102", "0104", "0106", "0107", "0111", "0112", "0113"})
BAR_FIELDS = ("AdjO", "AdjH", "AdjL", "AdjC", "AdjVo", "Va", "C")


def _retry(call, attempts=6):
    for attempt in range(attempts):
        try:
            return call()
        except MarketDataError as error:
            if "HTTP 429" not in str(error) and "HTTP 5" not in str(error) or attempt == attempts - 1:
                raise
            sleep(65)


def _number(value):
    return None if value is None else float(value)


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def fetch(source, root, start, end, log=print):
    root = Path(root)
    sessions = sorted(d for d, trading in _retry(lambda: source.calendar(start, end)).items() if trading)
    _write(root / "sessions.json", [str(d) for d in sessions])
    months = {}
    for day in sessions:
        months.setdefault((day.year, day.month), day)
    for first in months.values():
        path = root / "master" / f"{first:%Y-%m}.json"
        if path.exists():
            continue
        rows = _retry(lambda: list(source.records("/equities/master", {"date": str(first)})))
        _write(path, {r["Code"]: r["Mkt"] for r in rows
                      if r.get("ProdCat") == "011" and r["Code"].endswith("0") and r.get("Mkt") in GENERAL_MARKETS})
    for n, day in enumerate(sessions):
        path = root / "bars" / f"{day}.json"
        if path.exists():
            continue
        rows = _retry(lambda: list(source.records("/equities/bars/daily", {"date": str(day)})))
        _write(path, {r["Code"]: [*(_number(r.get(k)) for k in BAR_FIELDS),
                                  int(r.get("UL") == "1"), int(r.get("LL") == "1")] for r in rows})
        if n % 50 == 0:
            log(f"{day} ({n + 1}/{len(sessions)})")
    topix = _retry(lambda: list(source.records("/indices/bars/daily/topix", {"from": str(start), "to": str(end)})))
    _write(root / "topix.json", {r["Date"]: [_number(r["O"]), _number(r["C"])] for r in topix})
    return len(sessions)


def load(root):
    """Sessions, per-session bars ``{code: [o, h, l, c, vol, turnover, raw_close, ul, ll]}``, masters, TOPIX."""
    root = Path(root)
    sessions = [date.fromisoformat(d) for d in json.loads((root / "sessions.json").read_text())]
    masters = {p.stem: json.loads(p.read_text()) for p in (root / "master").glob("*.json")}
    topix = {date.fromisoformat(d): v for d, v in json.loads((root / "topix.json").read_text()).items()}

    def bars():
        for day in sessions:
            yield day, json.loads((root / "bars" / f"{day}.json").read_text())

    return sessions, bars, masters, topix
