"""The type of a stock by its results and its price (docs/analysis/type-rules, version v1), as of one day.

Up type A (raised forecasts with reason: two raises and no cut in 12 months, a wider margin, profit up this year) and
down types C (expectations run out: 12 months +100% or more at a forecast PER of 40 or more, or no forecast), D (a market
turning down: 12 months +50% or more and a cut within 6 months or profit turned down) and E (a loss with no forecast
profit). Over 6-12 months the down types lost about 10 points to their sector both in the explore period and in the
hold-out; A won in one, not in the other. Over 3 sessions from the next open (2018-2025, seen data) C, D and E touched
-3% in 54-71% of cases against 38% for stocks without a type; A did not differ. The user chose on 2026-12-25 that the
automatic watchlist leaves the down types out and that the page shows every type (``watch_fill``).

F (a theme surge after the fact: 20 sessions +50% or more, turnover of 20 sessions 3 times or more that of the 60 before,
and no profit behind it) was fixed before its check (protocol-f.md) and touched -3% within 3 sessions in 77% and 73% of
cases (2018-2022, 2023-2025) against 37-38% for all stocks: it is left out too, as a rough type. Its 6-month mean against
the sector was -9.9 points in the first period but -0.7 in the second (median -21.7): not a down type by the rule.
"""

from datetime import date, timedelta
import gzip
import json
import math
from pathlib import Path

from .valuation import add_months

DOWN = ("C", "D", "E")
ROUGH = ("F",)
AVOID = DOWN + ROUGH  # left out of the automatic watchlist
NAMES = {"A": "上方修正が続く", "B": "立て直し", "C": "期待の剥落", "D": "市況の下り", "E": "赤字", "F": "テーマの急騰後"}
YEAR, QUARTER, MONTH = 250, 60, 20  # sessions
SURGE, TURNOVER_RISE, TURNOVER_BEFORE = 0.5, 3.0, 60
FILE_DAYS = 900  # statements read back: 15 months for the year, a year before it, and the revisions of 12 months


def num(v):
    try:
        x = float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None
    return x if x is None or math.isfinite(x) else None


def op_of(r, prefix=""):
    """Operating profit, else ordinary profit (actual, or forecast with prefix F / NxF)."""
    v = num(r.get(prefix + "OP"))
    return v if v is not None else num(r.get(prefix + "OdP"))


def newest(rows):
    return max(rows, key=lambda r: (r["DiscDate"], "Consolidated" in (r.get("DocType") or "")))


def year_before(reps, r):
    try:
        end = date.fromisoformat(r["CurPerEn"])
    except (KeyError, ValueError, TypeError):
        return None
    target = add_months(end, -12)
    found = [x for x in reps if x.get("CurPerType") == r.get("CurPerType") and x.get("CurPerEn")
             and abs((date.fromisoformat(x["CurPerEn"]) - target).days) <= 20]
    return newest(found) if found else None


def statements(supply_root, codes, day):
    """``{code: [summary rows]}`` disclosed from ``FILE_DAYS`` before ``day`` to ``day``."""
    codes, out = set(codes), {}
    first = str(day - timedelta(days=FILE_DAYS))
    for p in sorted((Path(supply_root) / "fins_summary").glob("*.json.gz")):
        if not first <= p.name[:10] <= str(day):
            continue
        for r in json.loads(gzip.open(p).read()):
            if r.get("Code") in codes and "REIT" not in (r.get("DocType") or ""):
                out.setdefault(r["Code"], []).append(r)
    return out


def facts(rows, day):
    """The results facts the rules use, from one company's summary rows up to ``day``."""
    out = {}
    rows = [r for r in rows if r["DiscDate"] <= str(day)]
    reps = [r for r in rows if "FinancialStatements" in (r.get("DocType") or "")]
    fys = [r for r in reps if r.get("CurPerType") == "FY" and (r.get("CurPerEn") or "") >= str(add_months(day, -15))]
    if fys:
        now = newest(fys)
        prev = year_before(reps, now)
        op, sales = op_of(now), num(now.get("Sales"))
        out["op_fy"], out["plan_op"] = op, op_of(now, "NxF")
        if prev:
            pop, psales = op_of(prev), num(prev.get("Sales"))
            out["sales_growth_fy"] = sales / psales - 1 if sales and psales and psales > 0 else None
            if sales and psales and op is not None and pop is not None and sales > 0 and psales > 0:
                out["margin_change"] = op / sales - pop / psales
    if reps:
        last = newest(reps)
        prev = year_before(reps, last)
        a, b = op_of(last), op_of(prev) if prev else None
        out["q_yoy"] = a / b - 1 if a is not None and b and b > 0 else None
        out["q_loss"] = a is not None and a < 0
        older = [r for r in reps if r["DiscDate"] < last["DiscDate"] and r.get("CurPerEn") != last.get("CurPerEn")]
        if older:
            o = newest(older)
            po = year_before(reps, o)
            x, y = op_of(o), op_of(po) if po else None
            out["q_yoy_prev"] = x / y - 1 if x is not None and y and y > 0 else None
    ups = downs = 0
    last_dir, last_date, by_fy, eps = 0, None, {}, None
    for r in sorted(rows, key=lambda r: r["DiscDate"]):
        fy = r.get("CurPerType") == "FY"
        end = r.get("NxFYEn") if fy else r.get("CurFYEn")
        value = op_of(r, "NxF") if fy else op_of(r, "F")
        e = num(r.get("NxFEPS")) if fy else num(r.get("FEPS"))
        eps = e if e is not None else eps
        if not end or value is None:
            continue
        p = by_fy.get(end)
        if p is not None and p > 0 and str(add_months(day, -12)) < r["DiscDate"]:
            if value > p * 1.01:
                ups, last_dir, last_date = ups + 1, 1, r["DiscDate"]
            elif value < p * 0.99:
                downs, last_dir, last_date = downs + 1, -1, r["DiscDate"]
        by_fy[end] = value
    out["ups_12m"], out["downs_12m"] = ups, downs
    out["down_6m"] = last_dir == -1 and last_date > str(add_months(day, -6))
    out["eps_f"] = eps
    return out


def price_facts(closes, raw_close, turnover=()):
    """12-month, 3-month and 1-month returns from adjusted ``closes`` (oldest first), the forecast PER at ``raw_close``,
    and the mean turnover of the last 20 sessions over that of the 60 before (``turnover``, oldest first)."""
    turnover = list(turnover)
    before = turnover[-MONTH - TURNOVER_BEFORE:-MONTH]
    ratio = None
    if len(before) == TURNOVER_BEFORE and sum(before) > 0:
        ratio = (sum(turnover[-MONTH:]) / MONTH) / (sum(before) / TURNOVER_BEFORE)
    return dict(ret_12m=closes[-1] / closes[-YEAR - 1] - 1 if len(closes) > YEAR else None,
                ret_3m=closes[-1] / closes[-QUARTER - 1] - 1 if len(closes) > QUARTER else None,
                ret_1m=closes[-1] / closes[-MONTH - 1] - 1 if len(closes) > MONTH else None,
                turn_ratio=ratio, raw_close=raw_close)


def g(r, k, default):
    v = r.get(k)
    return default if v is None else v


def classify(r):
    """The v1 types of ``r`` (``facts`` and ``price_facts`` together)."""
    t = set()
    per = r["raw_close"] / r["eps_f"] if r.get("eps_f") and r["eps_f"] > 0 and r.get("raw_close") else None
    if g(r, "ups_12m", 0) >= 2 and g(r, "downs_12m", 0) == 0 and g(r, "margin_change", -1) > 0 and g(r, "q_yoy", -1) > 0:
        t.add("A")
    if g(r, "ret_12m", 0) >= 1.0 and (per is None or per >= 40):
        t.add("C")
    if g(r, "ret_12m", 0) >= 0.5 and (r.get("down_6m") or (g(r, "q_yoy", 0) < 0 and g(r, "q_yoy_prev", 0) > 0.2)):
        t.add("D")
    if r.get("q_loss") and (r.get("plan_op") is None or r["plan_op"] < 0):
        t.add("E")
    backed = not r.get("q_loss") and g(r, "q_yoy", 0) > 0
    if g(r, "ret_1m", 0) >= SURGE and g(r, "turn_ratio", 0) >= TURNOVER_RISE and not backed:
        t.add("F")
    return t


def types_for(supply_root, cache, codes, day):
    """``{code: sorted types}`` on ``day``; a stock without a year of prices is judged on its results only."""
    from .swing_data import load

    codes = sorted(set(codes))
    if not codes:
        return {}
    _, bars, _, _ = load(cache, day - timedelta(days=(YEAR + 5) * 2), day)
    history = {c: [] for c in codes}
    for _, rows in bars():
        for c in codes:
            b = rows.get(c)
            if b and b[3]:
                history[c].append((b[3], b[6], b[5] or 0))
    found = statements(supply_root, codes, day)
    out = {}
    for c in codes:
        h = history[c][-(YEAR + 5):]
        prices = price_facts([x[0] for x in h], h[-1][1] if h else None, [x[2] for x in h])
        out[c] = sorted(classify(dict(facts(found.get(c, []), day), **prices)))
    return out


def mark(types):
    """The page's words for ``types``, or ""."""
    parts = [kind + " " + "・".join(f"{t} {NAMES[t]}" for t in found) for kind, found in
             (("下がる型", [t for t in types if t in DOWN]), ("荒い型", [t for t in types if t in ROUGH])) if found]
    if parts:
        return "、".join(parts)
    return "上がる型 A（3日では差なし）" if "A" in types else ""
