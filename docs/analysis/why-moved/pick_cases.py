"""Pick, by data only, the stocks that rose or fell most against their 33-sector peers in each calendar year
2017-2025, and save the facts around the start of each move for the case study (README.md).

    python pick_cases.py   # -> cases.json

Rules (fixed before looking at the names):
- universe: in the month's listing, not ETF (9999), 20-session average turnover >= 500 million yen on the last
  session before the year;
- move: first session's open to last session's close of the year, minus the equal-weight average of the same
  sector in the universe;
- per year 2 risers and 2 fallers (3 in 2024 and 2025), at most 1 per sector per year and 2 per sector overall
  per side, in order of the move;
- start of the move: for a riser the lowest close of the year before its highest close; for a faller the highest
  close before its lowest close.
"""
import gzip
import json
import math
import os
import sys
from collections import deque
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
from stockpilot import swing_data  # noqa: E402

YEARS = range(2017, 2026)
MIN_YEN = 5e8
BIG_YEN = 5e9  # set B, added after seeing set A (mostly small speculative names)
PER_YEAR = {y: 3 if y >= 2024 else 2 for y in YEARS}
SECTOR_NAMES = {
    "0050": "水産・農林", "1050": "鉱業", "2050": "建設", "3050": "食料品", "3100": "繊維", "3150": "パルプ・紙",
    "3200": "化学", "3250": "医薬品", "3300": "石油・石炭", "3350": "ゴム", "3400": "ガラス・土石", "3450": "鉄鋼",
    "3500": "非鉄金属", "3550": "金属製品", "3600": "機械", "3650": "電気機器", "3700": "輸送用機器", "3750": "精密機器",
    "3800": "その他製品", "4050": "電気・ガス", "5050": "陸運", "5100": "海運", "5150": "空運", "5200": "倉庫・運輸",
    "5250": "情報・通信", "6050": "卸売", "6100": "小売", "7050": "銀行", "7100": "証券", "7150": "保険",
    "7200": "その他金融", "8050": "不動産", "9050": "サービス",
}


def gz(p):
    return json.loads(gzip.open(p).read())


def num(v):
    try:
        x = float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None
    return x if x is None or math.isfinite(x) else None


def names_at(day):
    """{code: company name} from the J-Quants listing saved by the daily run, if any."""
    out = {}
    for p in sorted((ROOT / "data" / "swing" / "master").glob("*.json*")):
        if p.name[:7] <= f"{day:%Y-%m}":
            try:
                rows = gz(p) if p.suffix == ".gz" else json.loads(p.read_text())
            except Exception:
                continue
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict) and r.get("Code") and r.get("CoName"):
                        out[r["Code"]] = r["CoName"]
    return out


def main():
    sessions, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=date(2016, 12, 1), last=date(2025, 12, 31))
    by_year = {y: [d for d in sessions if d.year == y] for y in YEARS}
    eve = {y: max(x for x in sessions if x < by_year[y][0]) for y in YEARS}
    path = {}          # code -> {day: (open, close, turnover)}
    turn = {}
    universe, big_universe = {}, {}
    for d, rows in bars():
        for c, b in rows.items():
            if b[3]:
                path.setdefault(c, {})[d] = (b[0], b[3], b[5] or 0)
                turn.setdefault(c, deque(maxlen=20)).append(b[5] or 0)
        for y in YEARS:
            if d == eve[y]:
                s33 = gz(ROOT / "data" / "supply" / "sector33" / f"{d:%Y-%m}.json.gz")
                market = masters.get(f"{d:%Y-%m}", {})
                big_universe[y] = {c: sum(turn[c]) / len(turn[c]) >= BIG_YEN for c in rows if c in turn and turn[c]}
                universe[y] = {c: s33[c] for c in rows if c in market and s33.get(c) not in (None, "9999")
                               and len(turn.get(c, ())) >= 15 and sum(turn[c]) / len(turn[c]) >= MIN_YEN}
    cases = []
    for y in YEARS:
        first, last = by_year[y][0], by_year[y][-1]
        moves = {}
        for c, sec in universe[y].items():
            p = path.get(c, {})
            if first in p and p[first][0]:
                end = p.get(last) or p[max(d for d in p if d <= last)]
                moves[c] = (end[1] / p[first][0] - 1) * 100
        secavg = {}
        for c, r in moves.items():
            secavg.setdefault(universe[y][c], []).append(r)
        secavg = {s: sum(v) / len(v) for s, v in secavg.items()}
        excess = {c: r - secavg[universe[y][c]] for c, r in moves.items()}
        big = {c for c in excess if big_universe[y].get(c)}
        for tier, side, order, quota in (
                ("A", "up", sorted(excess, key=lambda c: -excess[c]), PER_YEAR[y]),
                ("A", "down", sorted(excess, key=lambda c: excess[c]), PER_YEAR[y]),
                ("B", "up", sorted(big, key=lambda c: -excess[c]), 1),
                ("B", "down", sorted(big, key=lambda c: excess[c]), 1)):
            used_year = {x["sector"] for x in cases if x["year"] == y and x["side"] == side and x["set"] == tier}
            taken = {x["code"] for x in cases if x["year"] == y}
            got = 0
            for c in order:
                sec = universe[y][c]
                overall = sum(1 for x in cases if x["side"] == side and x["sector"] == sec and x["set"] == tier)
                if sec in used_year or overall >= 2 or c[:4] in taken:
                    continue
                days = sorted(d for d in path[c] if first <= d <= last)
                closes = [path[c][d][1] for d in days]
                if side == "up":
                    peak = max(range(len(days)), key=lambda i: closes[i])
                    turn_i = min(range(peak + 1), key=lambda i: closes[i])
                else:
                    peak = min(range(len(days)), key=lambda i: closes[i])
                    turn_i = max(range(peak + 1), key=lambda i: closes[i])
                peers = [x for x, s in universe[y].items() if s == sec]
                cases.append(dict(
                    set=tier, year=y, side=side, code=c[:4], sector=sec, sector_name=SECTOR_NAMES.get(sec, sec),
                    ret_pct=round(moves[c], 1), sector_pct=round(secavg[sec], 1), excess_pt=round(excess[c], 1),
                    peers=len(peers), start=str(days[turn_i]), extreme=str(days[peak]),
                    start_close=closes[turn_i], extreme_close=closes[peak],
                    turnover_before=round(sum(path[c][d][2] for d in days[max(0, turn_i - 20):turn_i])
                                          / max(1, min(20, turn_i)) / 1e8, 2),
                    turnover_after=round(sum(path[c][d][2] for d in days[turn_i:turn_i + 20])
                                         / max(1, len(days[turn_i:turn_i + 20])) / 1e8, 2)))
                used_year.add(sec)
                got += 1
                if got == quota:
                    break
    # disclosures from 120 days before to 30 days after the start of each move
    wanted = {(x["code"] + "0") for x in cases}
    disc = {}
    for f in sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz")):
        for r in gz(f):
            if r["Code"] in wanted:
                disc.setdefault(r["Code"], []).append(r)
    for x in cases:
        s = date.fromisoformat(x["start"])
        rows = [r for r in disc.get(x["code"] + "0", [])
                if s - timedelta(days=120) <= date.fromisoformat(r["DiscDate"]) <= s + timedelta(days=30)]
        x["disclosures"] = [dict(date=r["DiscDate"], type=r["DocType"], period=r.get("CurPerType"),
                                 sales=num(r.get("Sales")), op=num(r.get("OP")), np=num(r.get("NP")),
                                 f_op=num(r.get("FOP")) or num(r.get("NxFOP")), f_np=num(r.get("FNP")) or num(r.get("NxFNp")),
                                 f_div=num(r.get("FDivAnn")) or num(r.get("NxFDivAnn"))) for r in rows]
    (HERE / "cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1) + "\n")
    for x in cases:
        print(x["set"], x["year"], x["side"], x["code"], x["sector_name"], x["ret_pct"], x["excess_pt"], x["start"], x["extreme"],
              x["turnover_before"], x["turnover_after"], len(x["disclosures"]))


if __name__ == "__main__":
    main()
