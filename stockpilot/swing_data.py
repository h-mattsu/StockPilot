"""Local cache of every TSE issue's daily bars, monthly issue lists and TOPIX for swing-setup replays.

One request per session (all issues) keeps the download within a Light plan's rate limit. Files are written
once and never refreshed, so a replay reads the same bytes every time.

J-Quants adjusts past prices for every split up to the moment of the request, so a file fetched before a split is
not adjusted for it while files fetched later are. ``fetched.json`` keeps each file's fetch date and ``factors.json``
the adjustment factors (``AdjFactor`` other than 1) of each session since the oldest fetch; ``load`` rescales every
file to one reference date, the newest fetch or session of the window it reads.
"""

from datetime import date, datetime
import json
from pathlib import Path
from time import sleep

from .market import JAPAN, MarketDataError

# TSE general markets. 0105 (TOKYO PRO Market) and 0109 (ETFs and others) are left out.
GENERAL_MARKETS = frozenset({"0101", "0102", "0104", "0106", "0107", "0111", "0112", "0113"})
BAR_FIELDS = ("AdjO", "AdjH", "AdjL", "AdjC", "AdjVo", "Va", "C")
PRICES, VOLUME = (0, 1, 2, 3), 4  # positions in a saved bar that move with a split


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


def _read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _factors(rows):
    return {r["Code"]: float(r["AdjFactor"]) for r in rows if r.get("AdjFactor") not in (None, "") and
            float(r["AdjFactor"]) != 1.0}


def _record_adjustments(source, root, fetched_now, today):
    """Keep each bar file's fetch date and every adjustment factor that a file fetched earlier may be missing."""
    fetched = _read(root / "fetched.json", {})
    for path in sorted((root / "bars").glob("*.json")):  # files saved before fetch dates were kept
        if path.stem not in fetched:
            fetched[path.stem] = str(datetime.fromtimestamp(path.stat().st_mtime, JAPAN.timezone).date())
    fetched.update({str(day): str(today) for day in fetched_now})
    factors = _read(root / "factors.json", {})
    factors.update({str(day): f for day, f in fetched_now.items()})
    oldest = min(fetched.values(), default=None)
    for day in json.loads((root / "sessions.json").read_text()):
        if oldest and day > oldest and day not in factors and day in fetched:
            factors[day] = _factors(_retry(lambda: list(source.records("/equities/bars/daily", {"date": day}))))
    _write(root / "fetched.json", dict(sorted(fetched.items())))
    _write(root / "factors.json", dict(sorted(factors.items())))


def fetch(source, root, start, end, log=print, backfill=False, today=None):
    """Add the sessions from ``start`` to ``end`` to the cache.

    When a cache exists, only the days after its last session are requested: the plan's history window moves
    forward every day, so the original start date eventually becomes unavailable. Earlier files are kept.
    ``backfill`` requests every missing session from ``start`` instead, after a plan with a longer history.
    ``today`` is the fetch date kept for the adjustment of later splits (default: today in Japan).
    """
    root = Path(root)
    today = today or datetime.now(JAPAN.timezone).date()
    fetched_now = {}
    known = (json.loads((root / "sessions.json").read_text()) if (root / "sessions.json").exists() else [])
    if known and not backfill:
        start = max(start, date.fromisoformat(known[-1]))
    sessions = sorted(d for d, trading in _retry(lambda: source.calendar(start, end)).items() if trading)
    _write(root / "sessions.json", sorted({*known, *(str(d) for d in sessions)}))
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
        if not rows:
            raise MarketDataError(f"{day}: 日足が未配信です")
        fetched_now[day] = _factors(rows)
        _write(path, {r["Code"]: [*(_number(r.get(k)) for k in BAR_FIELDS),
                                  int(r.get("UL") == "1"), int(r.get("LL") == "1")] for r in rows})
        if n % 50 == 0:
            log(f"{day} ({n + 1}/{len(sessions)})")
    _record_adjustments(source, root, fetched_now, today)
    topix = _retry(lambda: list(source.records("/indices/bars/daily/topix", {"from": str(start), "to": str(end)})))
    saved = json.loads((root / "topix.json").read_text()) if (root / "topix.json").exists() else {}
    _write(root / "topix.json", {**saved, **{r["Date"]: [_number(r["O"]), _number(r["C"])] for r in topix}})
    return len(sessions)


def load(root, first=None, last=None):
    """Sessions, per-session bars ``{code: [o, h, l, c, vol, turnover, raw_close, ul, ll]}``, masters, TOPIX.

    ``first``/``last`` limit the sessions (inclusive) so a daily run reads only the window it needs. Prices and
    volumes are rescaled to the newest fetch date or session of the window, so a split between two fetches does not
    show up as a price jump, and the same files always give the same window.
    """
    root = Path(root)
    sessions = [date.fromisoformat(d) for d in json.loads((root / "sessions.json").read_text())]
    sessions = [d for d in sessions if (first is None or d >= first) and (last is None or d <= last)]
    masters = {p.stem: json.loads(p.read_text()) for p in (root / "master").glob("*.json")}
    topix = {date.fromisoformat(d): v for d, v in json.loads((root / "topix.json").read_text()).items()}

    fetched = _read(root / "fetched.json", {})
    factors = _read(root / "factors.json", {})
    reference = max([str(sessions[-1])] + [fetched[str(d)] for d in sessions if str(d) in fetched]) if sessions else ""

    scales = {}

    def scale(asof):
        """Per code, the factor that takes a file fetched on ``asof`` to the reference date."""
        if asof in scales:
            return scales[asof]
        out = scales[asof] = {}
        low, high, sign = (asof, reference, 1) if asof <= reference else (reference, asof, -1)
        for day, codes in factors.items():
            if low < day <= high:
                for code, f in codes.items():
                    out[code] = out.get(code, 1.0) * (f if sign > 0 else 1 / f)
        return out

    def bars():
        for day in sessions:
            rows = json.loads((root / "bars" / f"{day}.json").read_text())
            asof = fetched.get(str(day))
            for code, f in (scale(asof) if asof else {}).items():
                bar = rows.get(code)
                if bar:
                    for k in PRICES:
                        bar[k] = None if bar[k] is None else bar[k] * f
                    bar[VOLUME] = None if bar[VOLUME] is None else bar[VOLUME] / f
            yield day, rows

    return sessions, bars, masters, topix
