"""The US session before a Tokyo open, and how each TSE sector followed it.

``spx`` reads the S&P 500 closes from Cboe's ``SPX_History.csv``, kept as a copy in ``data/us`` (not in git) so a
measurement can be repeated on the same file. ``night_before`` gives, for a Tokyo session, the change of the last
US session before it (the "last night" of the morning check).

``sector_response`` measures, over the cached daily bars, how each TSE 33-sector moved after the US session: per 1%
of S&P 500, the gap at the open (previous close to open) and the whole day (previous close to close), and the
averages after a night of -2% or worse. Each sector's move on a day is the simple mean of its common stocks that
traded at least 500 million yen the day before. It is a description of seen data (2017-2026), not a test: the
watchlist page shows it as how strongly each watched stock tends to follow last night's US.
"""

from bisect import bisect_left
import csv
from datetime import date
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from statistics import fmean
from urllib.request import Request, urlopen

SPX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv"
SPX_CACHE = "data/us/SPX_History.csv"
MIN_TURNOVER = 5e8
BIG_DROP = -2.0
FIRST = date(2017, 1, 1)
NAMES = {"0050": "水産・農林", "1050": "鉱業", "2050": "建設", "3050": "食料品", "3100": "繊維", "3150": "パルプ・紙",
         "3200": "化学", "3250": "医薬品", "3300": "石油・石炭", "3350": "ゴム", "3400": "ガラス・土石", "3450": "鉄鋼",
         "3500": "非鉄金属", "3550": "金属製品", "3600": "機械", "3650": "電気機器", "3700": "輸送用機器",
         "3750": "精密機器", "3800": "その他製品", "4050": "電気・ガス", "5050": "陸運", "5100": "海運", "5150": "空運",
         "5200": "倉庫・運輸", "5250": "情報・通信", "6050": "卸売", "6100": "小売", "7050": "銀行",
         "7100": "証券・商品先物", "7150": "保険", "7200": "その他金融", "8050": "不動産", "9050": "サービス"}


def download(url=SPX_URL):
    return urlopen(Request(url, headers={"User-Agent": "stockpilot"}), timeout=120).read()


def spx(cache=SPX_CACHE, refresh=False, fetch=download):
    """``({date: close}, sha256 of the file)``; the file is downloaded when missing or ``refresh``."""
    path = Path(cache)
    if refresh or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fetch(SPX_URL))
    raw = path.read_bytes()
    rows = list(csv.reader(StringIO(raw.decode("utf-8-sig"))))
    if not rows or rows[0][0] != "DATE":
        raise ValueError("SPX: Cboe のCSV形式を確認できません")
    out = {}
    for row in rows[1:]:
        if row and row[-1]:
            month, day, year = (int(x) for x in row[0].split("/"))
            out[date(year, month, day)] = float(row[-1])
    return out, sha256(raw).hexdigest()


def changes(closes):
    """``{US session: % change from the session before}``."""
    days = sorted(closes)
    return {d: 100 * (closes[d] / closes[p] - 1) for p, d in zip(days, days[1:])}


class Nights:
    """The last US session before a Tokyo date, and its change."""

    def __init__(self, change):
        self.change = change
        self.days = sorted(change)

    def before(self, day, max_gap=4):
        i = bisect_left(self.days, day) - 1
        if i < 0 or (day - self.days[i]).days > max_gap:
            return None
        return self.change[self.days[i]]


def read_sectors(supply_root, day, cache={}):
    from .supply_backtest import read_sectors as read

    key = (str(supply_root), f"{day:%Y-%m}")
    if key not in cache:
        cache[key] = read(supply_root, day)
    return cache[key]


def sector_days(root, supply_root, nights, first=FIRST, last=None):
    """``[(day, us change, {sector: (gap %, intraday %, day %)})]`` per Tokyo session."""
    from .swing_data import load

    _, bars, _, _ = load(root, first, last)
    out, prev = [], None
    for day, today in bars():
        us = nights.before(day)
        sectors = read_sectors(supply_root, day)
        if prev is not None and us is not None and sectors:
            sums = {}
            for code, b in today.items():
                p = prev.get(code)
                sector = sectors.get(code)
                if not p or None in (b[0], b[3], p[3]) or (p[5] or 0) < MIN_TURNOVER or sector in (None, "9999"):
                    continue
                s = sums.setdefault(sector, [0, 0.0, 0.0, 0.0])
                s[0] += 1
                s[1] += 100 * (b[0] / p[3] - 1)
                s[2] += 100 * (b[3] / b[0] - 1)
                s[3] += 100 * (b[3] / p[3] - 1)
            out.append((day, us, {k: (s[1] / s[0], s[2] / s[0], s[3] / s[0]) for k, s in sums.items() if s[0] >= 3}))
        prev = today
    return out


def slope(xs, ys):
    mx = fmean(xs)
    var = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * y for x, y in zip(xs, ys)) / var


def sector_response(days, min_days=500):
    """Per sector: % at the open and over the day per 1% of S&P 500, and the averages after a -2% night."""
    out = {}
    for code, name in NAMES.items():
        rows = [(us, x[code]) for _, us, x in days if code in x]
        if len(rows) < min_days:
            continue
        us = [r[0] for r in rows]
        drops = [v for u, v in rows if u <= BIG_DROP]
        out[code] = dict(name=name, days=len(rows), gap_per_pct=round(slope(us, [v[0] for _, v in rows]), 2),
                         day_per_pct=round(slope(us, [v[2] for _, v in rows]), 2), drop_days=len(drops),
                         after_drop=dict(gap_pct=round(fmean(v[0] for v in drops), 2),
                                         intraday_pct=round(fmean(v[1] for v in drops), 2),
                                         day_pct=round(fmean(v[2] for v in drops), 2)) if drops else None)
    return out


def market_by_night(days, edges=(-2, -1, -0.3, 0.3, 1, 2)):
    """The sectors' mean per night bucket: days, gap, intraday, day, share of days up from the open."""
    labels = [f"≤{edges[0]}%"] + [f"{a}〜{b}%" for a, b in zip(edges, edges[1:])] + [f">{edges[-1]}%"]
    groups = {k: [] for k in labels}
    for _, us, x in days:
        if not x:
            continue
        i = sum(us > e for e in edges)
        groups[labels[i]].append([fmean(v[k] for v in x.values()) for k in range(3)])
    return {k: dict(days=len(v), gap_pct=round(fmean(r[0] for r in v), 2), intraday_pct=round(fmean(r[1] for r in v), 2),
                    day_pct=round(fmean(r[2] for r in v), 2),
                    intraday_up_pct=round(100 * sum(r[1] > 0 for r in v) / len(v))) for k, v in groups.items() if v}


DEPTHS = (0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.07)
MAX_LOT, STOP = 300_000, 0.03


def deep_limits(root, supply_root, nights, first=FIRST, last=None):
    """Per night bucket and depth under the previous close (0: at the open): how often the limit filled, and the mean of
    selling at -3% or the day's close. On daily bars the order is certain: a low 3% under the purchase comes after it."""
    from .swing_data import load

    _, bars, _, _ = load(root, first, last)
    orders, fills, days, prev = {}, {}, {}, None
    for day, today in bars():
        us = nights.before(day)
        name = None if us is None else "≤-3%" if us <= -3 else "-3〜-2%" if us <= -2 else "-1〜1%" if abs(us) < 1 \
            else "≥3%" if us >= 3 else "2〜3%" if us >= 2 else None
        if prev is not None and name:
            sectors = read_sectors(supply_root, day) or {}
            days.setdefault(name, set()).add(day)
            for code, p in prev.items():
                b = today.get(code)
                if (p[5] or 0) < MIN_TURNOVER or not p[3] or not p[6] or p[6] * 100 > MAX_LOT \
                        or sectors.get(code) in (None, "9999") or not b or None in b[:4]:
                    continue
                for depth in DEPTHS:
                    key, limit = (name, depth), p[3] * (1 - depth)
                    orders[key] = orders.get(key, 0) + 1
                    if depth and b[2] >= limit:
                        continue
                    buy = min(b[0], limit) if depth else b[0]
                    stopped = b[2] <= buy * (1 - STOP)
                    fills.setdefault(key, []).append((-100 * STOP if stopped else 100 * (b[3] / buy - 1), stopped))
        prev = today
    return {name: dict(days=len(found), depths={f"{100 * d:g}": dict(
        orders=orders[name, d], filled_pct=round(100 * len(v) / orders[name, d], 1), mean_pct=round(fmean(x for x, _ in v), 2),
        stop_pct=round(100 * fmean(s for _, s in v), 1)) for d in DEPTHS if (v := fills.get((name, d)))})
        for name, found in days.items()}


def run(root, supply_root, out, last=None, refresh=False):
    closes, digest = spx(refresh=refresh)
    days = sector_days(root, supply_root, Nights(changes(closes)), FIRST, last)
    result = dict(spx_sha256=digest, spx_last=str(max(closes)), first=str(days[0][0]), last=str(days[-1][0]),
                  sessions=len(days), min_turnover_yen=MIN_TURNOVER, big_drop_pct=BIG_DROP,
                  market=market_by_night(days), sectors=sector_response(days))
    Path(out).mkdir(parents=True, exist_ok=True)
    deep = dict(spx_sha256=digest, first=result["first"], last=result["last"], max_lot_yen=MAX_LOT, stop_pct=-100 * STOP,
                nights=deep_limits(root, supply_root, Nights(changes(closes)), FIRST, last))
    (Path(out) / "deep-limits.json").write_text(json.dumps(deep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (Path(out) / "sectors.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return result
