"""Point-in-time facts for every liquid stock at each start, and its later return against its sector.

    python collect.py OUT.json.gz   # starts: June/December ends 2018-06 .. 2025-06, plus 2026-12-24 (no outcome yet)

Facts use only statements disclosed on or before the start day. Outcome: next session's open to the close
6 and 12 months later, minus the equal-weight average of the same 33 sector (percentage points).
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
from stockpilot.valuation import add_months  # noqa: E402

POINTS = [(y, m) for y in range(2018, 2026) for m in (6, 12) if (y, m) != (2025, 12)]
CURRENT = date(2026, 12, 24)
MIN_YEN = 1e8
HISTORY = 750  # sessions kept for the 3-year high


def num(v):
    try:
        x = float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None
    return x if x is None or math.isfinite(x) else None


def gz(p):
    return json.loads(gzip.open(p).read())


def op_of(r, prefix=""):
    """Operating profit, else ordinary profit, of a report (actual, or forecast with prefix F / NxF)."""
    v = num(r.get(prefix + "OP"))
    return v if v is not None else num(r.get(prefix + "OdP"))


class Fins:
    def __init__(self):
        self.files = sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz"))
        self.i = 0
        self.reports = {}   # code -> [statements] (all periods)
        self.fc = {}        # code -> [(date, fy_end, op forecast)]
        self.eps = {}
        self.first = {}     # code -> first disclosure date seen
        self.div_actual = {}  # code -> annual dividend of the last full year (actual)
        self.div_forecast = {}  # code -> latest forecast annual dividend

    def upto(self, day):
        while self.i < len(self.files) and self.files[self.i].name[:10] <= str(day):
            for r in gz(self.files[self.i]):
                c, doc = r["Code"], r.get("DocType") or ""
                if "REIT" in doc:
                    continue
                self.first.setdefault(c, r["DiscDate"])
                fy = r.get("CurPerType") == "FY"
                if "FinancialStatements" in doc:
                    self.reports.setdefault(c, []).append(r)
                f_end = r.get("NxFYEn") if fy else r.get("CurFYEn")
                f_op = op_of(r, "NxF") if fy else op_of(r, "F")
                if f_end and f_op is not None:
                    self.fc.setdefault(c, []).append((r["DiscDate"], f_end, f_op))
                if fy and num(r.get("DivAnn")) is not None:
                    self.div_actual[c] = num(r.get("DivAnn"))
                dv = num(r.get("NxFDivAnn")) if fy else num(r.get("FDivAnn"))
                if dv is not None:
                    self.div_forecast[c] = dv
                e = num(r.get("NxFEPS")) if fy else num(r.get("FEPS"))
                if e is not None:
                    self.eps[c] = e
            self.i += 1

    def facts(self, c, day):
        out = {}
        reps = [r for r in self.reports.get(c, []) if r["DiscDate"] <= str(day)]
        fys = [r for r in reps if r.get("CurPerType") == "FY" and r.get("CurPerEn", "") >= str(add_months(day, -15))]
        if fys:
            now = max(fys, key=lambda r: (r["DiscDate"], "Consolidated" in r["DocType"]))
            prev = self.same_period_year_before(reps, now)
            op, sales = op_of(now), num(now.get("Sales"))
            out["op_fy"] = op
            out["plan_growth"] = (op_of(now, "NxF") / op - 1) if op and op > 0 and op_of(now, "NxF") is not None else None
            out["plan_op"] = op_of(now, "NxF")
            if prev:
                pop, psales = op_of(prev), num(prev.get("Sales"))
                out["op_growth_fy"] = op / pop - 1 if op is not None and pop and pop > 0 else None
                out["sales_growth_fy"] = sales / psales - 1 if sales and psales and psales > 0 else None
                if sales and psales and op is not None and pop is not None and sales > 0 and psales > 0:
                    out["margin_change"] = op / sales - pop / psales
        # latest quarter (cumulative) against the same period a year earlier
        if reps:
            last = max(reps, key=lambda r: (r["DiscDate"], "Consolidated" in r["DocType"]))
            prev = self.same_period_year_before(reps, last)
            a, b = op_of(last), op_of(prev) if prev else None
            out["q_yoy"] = a / b - 1 if a is not None and b and b > 0 else None
            out["q_loss"] = a is not None and a < 0
            # the quarter before
            older = [r for r in reps if r["DiscDate"] < last["DiscDate"] and r.get("CurPerEn") != last.get("CurPerEn")]
            if older:
                o = max(older, key=lambda r: (r["DiscDate"], "Consolidated" in r["DocType"]))
                po = self.same_period_year_before(reps, o)
                x, y = op_of(o), op_of(po) if po else None
                out["q_yoy_prev"] = x / y - 1 if x is not None and y and y > 0 else None
        # forecast revisions within 12 months: changes of the forecast for the same fiscal year
        seq = [t for t in self.fc.get(c, []) if t[0] <= str(day)]
        ups = downs = ups05 = downs05 = 0
        last_dir, last_date = 0, None
        by_fy = {}
        for d, fy_end, v in seq:
            p = by_fy.get(fy_end)
            if p is not None and p > 0 and str(add_months(day, -12)) < d:
                if v > p * 1.01:
                    ups += 1
                    last_dir, last_date = 1, d
                elif v < p * 0.99:
                    downs += 1
                    last_dir, last_date = -1, d
                if v > p * 1.005:
                    ups05 += 1
                elif v < p * 0.995:
                    downs05 += 1
            by_fy[fy_end] = v
        out["ups_12m_05"], out["downs_12m_05"] = ups05, downs05
        a, f = self.div_actual.get(c), self.div_forecast.get(c)
        out["div_up"] = a is not None and f is not None and f > a
        out["ups_12m"], out["downs_12m"] = ups, downs
        out["down_6m"] = last_dir == -1 and last_date is not None and last_date > str(add_months(day, -6))
        out["listed_days"] = (day - date.fromisoformat(self.first[c])).days if c in self.first else None
        out["eps_f"] = self.eps.get(c)
        return out

    @staticmethod
    def same_period_year_before(reps, r):
        try:
            end = date.fromisoformat(r["CurPerEn"])
        except (KeyError, ValueError):
            return None
        target = add_months(end, -12)
        cands = [x for x in reps if x.get("CurPerType") == r.get("CurPerType") and x.get("CurPerEn")
                 and abs((date.fromisoformat(x["CurPerEn"]) - target).days) <= 20]
        return max(cands, key=lambda x: (x["DiscDate"], "Consolidated" in x["DocType"])) if cands else None


def main(out_path):
    sessions = [date.fromisoformat(d) for d in json.loads((ROOT / "data" / "swing" / "sessions.json").read_text())]
    starts = [max(s for s in sessions if s <= date(y, m, 30)) for y, m in POINTS] + [CURRENT]
    entry = {s: min((d for d in sessions if d > s), default=None) for s in starts}
    exits = {}
    for s in starts:
        for m in (6, 12):
            if entry[s] and add_months(entry[s], m) <= sessions[-1]:
                exits[(s, m)] = max(d for d in sessions if d <= add_months(entry[s], m))
    _, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=min(starts) - timedelta(days=1100))
    fins = Fins()
    hist, turn, raw, last_close, rng = {}, {}, {}, {}, {}
    short = {}  # start -> (entry, third session)
    for s in starts:
        if entry[s]:
            i = sessions.index(entry[s])
            if i + 2 < len(sessions):
                short[s] = sessions[i:i + 3]
    short_days = {d: [s for s, w in short.items() if d in w] for w in short.values() for d in w}
    lows3, close3 = {}, {}
    snaps, opens, closes = {}, {}, {}
    exit_days = set(exits.values())
    entry_days = {v: k for k, v in entry.items() if v}
    for d, rows in bars():
        for c, b in rows.items():
            if b[3]:
                hist.setdefault(c, deque(maxlen=HISTORY)).append(b[3])
                turn.setdefault(c, deque(maxlen=20)).append(b[5] or 0)
                raw[c] = b[6]
                last_close[c] = b[3]
                if b[1] and b[2]:
                    rng.setdefault(c, deque(maxlen=20)).append((b[1] - b[2]) / b[3])
        if d in starts:
            fins.upto(d)
            s33 = gz(ROOT / "data" / "supply" / "sector33" / f"{d:%Y-%m}.json.gz")
            market = masters.get(f"{d:%Y-%m}", {})
            snap = {}
            for c in rows:
                if c not in market or s33.get(c) in (None, "9999") or len(turn.get(c, ())) < 20:
                    continue
                if sum(turn[c]) / 20 < MIN_YEN:
                    continue
                h = list(hist[c])
                f = fins.facts(c, d)
                price = raw.get(c)
                f["per"] = price / f["eps_f"] if f.get("eps_f") and f["eps_f"] > 0 and price else None
                f["ret_12m"] = h[-1] / h[-251] - 1 if len(h) >= 251 else None
                f["ret_3m"] = h[-1] / h[-61] - 1 if len(h) >= 61 else None
                f["from_high_1y"] = h[-1] / max(h[-250:]) - 1
                f["from_high_3y"] = h[-1] / max(h) - 1 if len(h) >= 500 else None
                f["sector"] = s33[c]
                f["turnover_oku"] = round(sum(turn[c]) / 20 / 1e8, 2)
                f["range20"] = sum(rng[c]) / len(rng[c]) if rng.get(c) else None
                snap[c] = f
            snaps[d] = snap
        if d in entry_days:
            opens[entry_days[d]] = {c: b[0] for c, b in rows.items() if b[0]}
        for s in short_days.get(d, ()):
            for c, b in rows.items():
                if b[2]:
                    lows3.setdefault(s, {}).setdefault(c, []).append(b[2])
            if d == short[s][2]:
                close3[s] = {c: b[3] for c, b in rows.items() if b[3]}
        if d in exit_days:
            closes[d] = dict(last_close)
    out = []
    for s in starts:
        snap = snaps[s]
        res = {}
        for m in (6, 12):
            if (s, m) not in exits:
                continue
            cl, op = closes[exits[(s, m)]], opens[s]
            ret = {c: cl[c] / op[c] - 1 for c in snap if c in op and c in cl}
            by = {}
            for c, r in ret.items():
                by.setdefault(snap[c]["sector"], []).append(r)
            avg = {k: sum(v) / len(v) for k, v in by.items()}
            res[m] = {c: round((r - avg[snap[c]["sector"]]) * 100, 2) for c, r in ret.items()}
        ex3, touch3 = {}, {}
        if s in close3:
            op, cl = opens[s], close3[s]
            ret = {c: cl[c] / op[c] - 1 for c in snap if c in op and c in cl}
            by = {}
            for c, r in ret.items():
                by.setdefault(snap[c]["sector"], []).append(r)
            avg = {k: sum(v) / len(v) for k, v in by.items()}
            ex3 = {c: round((r - avg[snap[c]["sector"]]) * 100, 2) for c, r in ret.items()}
            touch3 = {c: min(lows3[s][c][:3]) <= op[c] * 0.97 for c in snap
                      if c in op and len(lows3[s].get(c, [])) >= 3}
        rows = {}
        for c, f in snap.items():
            rows[c] = dict(f, ex6=res.get(6, {}).get(c), ex12=res.get(12, {}).get(c), ex3=ex3.get(c), touch3=touch3.get(c))
        out.append(dict(start=str(s), rows=rows))
    with gzip.open(out_path, "wt") as fh:
        json.dump(out, fh, default=str)
    print("saved", out_path, [(x["start"], len(x["rows"])) for x in out])


if __name__ == "__main__":
    main(sys.argv[1])
