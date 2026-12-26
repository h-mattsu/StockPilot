"""Current results and growth of the 2026-12-25 candidates (record-2026-12-25.json), from statements disclosed by that day.

    cd docs/analysis/type-rules && STOCKPILOT_ROOT=/workspaces/StockPilot python3 ../thematic/growth.py OUT.json

For each company, from the latest statement:
- ytd_sales / ytd_op: sales and operating profit of the year so far against the same period a year earlier (%).
- fy_op_growth: the company's operating profit forecast for this year against last year's actual (%).
- progress_gap: share of this year's forecast already earned, minus the even pace (1Q 25, 2Q 50, 3Q 75, points).
- op_margin: operating margin of the year so far (%); margin_change: against the same period a year earlier (points).
- sales_3y: yearly growth of sales over the last three full years (%).
Grades (fixed rules, written before the table was made):
- now (今の業績): A if ytd_op >= 15 and ytd_sales >= 5; C if ytd_op < 0; otherwise B.
- next (伸び): A if fy_op_growth >= 10 and progress_gap >= 0 and sales_3y >= 5; C if fy_op_growth < 0 or progress_gap <= -10; otherwise B.
Statements are ordered by disclosure day, then period end (some companies file several periods on one day).
A blank forecast falls back to the latest forecast given for the same year. Banks give no operating or ordinary
profit forecast; their fy_op_growth stays empty.
progress_last: the same share a year earlier (last year's same period against last year's actual), to read
seasonal companies whose profit comes late in the year; it does not change the grades.
A full-year statement (4Q) has no progress yet; the gap is then taken as 0 and the next year's forecast is used.
"""
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "type-rules"))
from collect import Fins, num, op_of  # noqa: E402

DAY = date(2026, 12, 25)
PACE = {"1Q": 25, "2Q": 50, "3Q": 75}


def pct(a, b):
    return round((a / b - 1) * 100, 1) if a is not None and b and b > 0 else None


def facts(reps):
    reps = sorted((r for r in reps if r["DiscDate"] <= str(DAY)), key=lambda r: (r["DiscDate"], r.get("CurPerEn") or "", r.get("DiscTime") or ""))
    by = {}
    for r in reps:  # latest version of each (period type, fiscal year end)
        by[(r.get("CurPerType"), r.get("CurFYEn"))] = r
    last = reps[-1]
    pt, fy_end = last.get("CurPerType"), last.get("CurFYEn")
    prev_fy_end = str(int(fy_end[:4]) - 1) + fy_end[4:]
    prev = by.get((pt, prev_fy_end))
    fys = sorted((k[1], r) for k, r in by.items() if k[0] == "FY")
    out = {"period": f"{fy_end[:7]} {pt}", "disclosed": last["DiscDate"]}
    s, o, ps, po = num(last.get("Sales")), op_of(last), num(prev.get("Sales")) if prev else None, op_of(prev) if prev else None
    out["ytd_sales"], out["ytd_op"] = pct(s, ps), pct(o, po)
    out["op_margin"] = round(o / s * 100, 1) if o is not None and s else None
    pm = po / ps * 100 if po is not None and ps else None
    out["margin_change"] = round(out["op_margin"] - pm, 1) if out["op_margin"] is not None and pm is not None else None
    if pt == "FY":
        fop, base = op_of(last, "NxF"), o
        out["progress_gap"] = 0
    else:
        fop = op_of(last, "F")
        if fop is None:  # some statements leave the forecast blank: take the latest one given for the same year
            fop = next((op_of(r, "F") for r in reversed(reps) if r.get("CurFYEn") == fy_end and op_of(r, "F") is not None), None)
        base = op_of(fys[-1][1]) if fys and fys[-1][0] < fy_end else None
        out["progress_gap"] = round(o / fop * 100 - PACE[pt], 1) if o is not None and fop and fop > 0 and pt in PACE else None
    out["fy_op_growth"] = pct(fop, base)
    lf = op_of(fys[-1][1]) if fys and fys[-1][0] == prev_fy_end else None
    out["progress_last"] = round(po / lf * 100 - PACE[pt], 1) if pt in PACE and po is not None and lf and lf > 0 else None
    full = [num(r.get("Sales")) for _, r in fys if num(r.get("Sales"))]
    out["sales_3y"] = round(((full[-1] / full[-4]) ** (1 / 3) - 1) * 100, 1) if len(full) >= 4 else None
    return out


def grade(f):
    y, s = f["ytd_op"], f["ytd_sales"]
    now = "C" if y is not None and y < 0 else "A" if y is not None and s is not None and y >= 15 and s >= 5 else "B"
    g, p, c = f["fy_op_growth"], f["progress_gap"], f["sales_3y"]
    if (g is not None and g < 0) or (p is not None and p <= -10):
        nxt = "C"
    elif g is not None and p is not None and c is not None and g >= 10 and p >= 0 and c >= 5:
        nxt = "A"
    else:
        nxt = "B"
    return now, nxt


def main(out_path, record="record-2026-12-25.json"):
    rec = json.loads((HERE / record).read_text())
    fins = Fins()
    fins.upto(DAY)
    rows = []
    for r in rec["rows"]:
        f = facts(fins.reports[r["code"] + "0"])
        f["now"], f["next"] = grade(f)
        rows.append({"code": r["code"], "name": r["name"], "theme": r["theme"], "verdict": r["verdict"], **f})
    Path(out_path).write_text(json.dumps({"day": str(DAY), "source": record, "rows": rows}, ensure_ascii=False, indent=1) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:3])  # OUT.json [RECORD], the record of 2026-12-25 by default
