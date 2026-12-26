"""Buy / wait / pass for the 2026-12-25 candidates, by the rules of protocol-judge-2026-12-25.md.

    cd docs/analysis/type-rules && STOCKPILOT_ROOT=/workspaces/StockPilot python3 ../thematic/judge.py OUT.json
Business days to the estimated earnings day count the sessions in the data, then weekdays (year-end holidays
are counted as days, so the count can be a few days high).
"""
import json
import math
import os
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
sys.path.insert(0, str(HERE.parent / "type-rules"))
from stockpilot import swing_data  # noqa: E402
from collect import Fins  # noqa: E402

ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
DAY = date(2026, 12, 25)
NEXT = {"1Q": "2Q", "2Q": "3Q", "3Q": "FY", "FY": "1Q"}
RANK = {"A": 0, "B": 1, "C": 2}


def tick(p):
    return 1 if p <= 3000 else 5 if p <= 5000 else 10 if p <= 30000 else 50


def next_earnings(reps, pt, fy_end):
    """Last year's disclosure day of the next quarter, plus one year."""
    nxt = NEXT[pt]
    target_fy = fy_end if nxt != "1Q" else str(int(fy_end[:4]) + 1) + fy_end[4:]
    last_year_fy = str(int(target_fy[:4]) - 1) + target_fy[4:]
    days = [r["DiscDate"] for r in reps if r.get("CurPerType") == nxt and r.get("CurFYEn") == last_year_fy]
    if not days:
        return None
    d = date.fromisoformat(min(days))
    return d.replace(year=d.year + 1)


def main(out_path, record="record-2026-12-25.json", growth_file="growth-2026-12-25.json"):
    growth = {r["code"]: r for r in json.loads((HERE / growth_file).read_text())["rows"]}
    rec = json.loads((HERE / record).read_text())
    sessions, bars, _, _ = swing_data.load(ROOT / "data" / "swing", first=DAY - timedelta(days=60))
    codes = {r["code"] + "0" for r in rec["rows"]}
    closes = {c: [] for c in codes}
    for d, rows in bars():
        if d > DAY:
            break
        for c in codes:
            b = rows.get(c)
            if b and b[3]:
                closes[c].append((b[3], b[6] or b[3]))  # adjusted, raw close
    future = [s for s in sessions if s > DAY]
    fins = Fins()
    fins.upto(DAY)
    rows = []
    for r in rec["rows"]:
        c, g = r["code"], growth[r["code"]]
        adj = [x[0] for x in closes[c + "0"]]
        close, k = closes[c + "0"][-1][1], closes[c + "0"][-1][1] / adj[-1]
        cl = adj
        ma25 = sum(cl[-25:]) / 25 * k  # in today's yen
        cl = [x * k for x in cl]
        dev25 = round((close / ma25 - 1) * 100, 1)
        ret20 = round((close / cl[-21] - 1) * 100, 1)
        pt, fy_end = g["period"].split()[1], None
        reps = fins.reports[c + "0"]
        fy_end = max(x["CurFYEn"] for x in reps if x["DiscDate"] <= str(DAY) and x.get("CurPerType") == pt and x["CurFYEn"][:7] == g["period"][:7])
        ne = next_earnings(reps, pt, fy_end)
        # business days from 12/25 to the estimated day (sessions known in data; past their end, weekdays)
        if ne:
            bd = sum(1 for s in future if s <= ne)
            if not future or ne > future[-1]:
                d, bd = (future[-1] if future else DAY), len(future)
                while d < ne:
                    d += timedelta(days=1)
                    bd += d.weekday() < 5
        else:
            bd = None
        row = {"code": c, "name": r["name"], "theme": r["theme"], "now": g["now"], "next": g["next"],
               "ytd_op": g["ytd_op"], "close": close, "ma25": round(ma25, 1), "dev25": dev25, "ret20": ret20,
               "next_earnings": str(ne) if ne else None, "days_to_earnings": bd}
        if g["next"] == "C":
            seasonal = g["progress_gap"] is not None and g["progress_last"] is not None and g["progress_gap"] >= g["progress_last"]
            modest = g["ytd_op"] is not None and g["ytd_op"] >= 15
            row["judgment"], row["why"] = ("待つ", "決算で確かめる") if seasonal or modest else ("見送り", "伸びが C")
        elif bd is not None and bd <= 10:
            row["judgment"], row["why"] = "待つ", "決算が近い"
        elif dev25 > 5 or ret20 > 10:
            row["judgment"], row["why"] = "待つ", "過熱"
        else:
            row["judgment"], row["why"] = "買ってもいい", ""
        rows.append(row)
    by_theme = {}
    for row in rows:
        if row["judgment"] == "買ってもいい":
            by_theme.setdefault(row["theme"], []).append(row)
    for group in by_theme.values():
        group.sort(key=lambda x: (RANK[x["now"]] + RANK[x["next"]], RANK[x["next"]], -(x["ytd_op"] or 0)))
        for row in group[2:]:
            row["judgment"], row["why"] = "待つ", "同じテーマの上限"
    for row in rows:
        if row["judgment"] == "買ってもいい":
            p = min(row["close"], row["ma25"])
            t = tick(p)
            row["buy"] = math.floor(p / t) * t
            row["stop"] = math.floor(row["buy"] * 0.92 / tick(row["buy"] * 0.92)) * tick(row["buy"] * 0.92)
    Path(out_path).write_text(json.dumps({"day": str(DAY), "rules": "protocol-judge-2026-12-25.md",
                                         **({} if record == "record-2026-12-25.json" else {"record": record}), "rows": rows}, ensure_ascii=False, indent=1) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:4])  # OUT.json [RECORD GROWTH], the record of 2026-12-25 by default
