"""Type rules by version, and their check on the collected rows (protocol.md).

    python rules.py ROWS.json.gz explore v1      # 2018-06..2022-12
    python rules.py ROWS.json.gz holdout v1      # 2023-06..2025-06, once per version
    python rules.py ROWS.json.gz why v1 A        # hits and misses of one type on the explore period
    python rules.py ROWS.json.gz now v1 [codes]  # 2026-12-24
"""
import gzip
import json
import sys
from statistics import mean, median

UP, DOWN = ("A", "B"), ("C", "D", "E")
NAMES = {"A": "理由が続く上方修正", "B": "立て直し", "C": "期待の剥落", "D": "市況の下り", "E": "赤字"}


def g(r, k, default=None):
    v = r.get(k)
    return default if v is None else v


def v1(r):
    t = set()
    if g(r, "ups_12m", 0) >= 2 and g(r, "downs_12m", 0) == 0 and g(r, "margin_change", -1) > 0 and g(r, "q_yoy", -1) > 0:
        t.add("A")
    if (g(r, "from_high_3y", 0) <= -0.4 and g(r, "plan_growth", 0) >= 0.3 and g(r, "q_yoy", -1) > 0
            and g(r, "op_fy", -1) > 0):
        t.add("B")
    if g(r, "ret_12m", 0) >= 1.0 and (r.get("per") is None or r["per"] >= 40):
        t.add("C")
    if g(r, "ret_12m", 0) >= 0.5 and (r.get("down_6m") or (g(r, "q_yoy", 0) < 0 and g(r, "q_yoy_prev", 0) > 0.2)):
        t.add("D")
    if r.get("q_loss") and (r.get("plan_op") is None or r["plan_op"] < 0):
        t.add("E")
    return t


def v2(r):
    """v1 + A: the price has not run yet (12 months <= +20%, 3 months <= 0); B: beaten down (12 months <= -20%)."""
    t = v1(r)
    if "A" in t and not (g(r, "ret_12m", 1) <= 0.2 and g(r, "ret_3m", 1) <= 0):
        t.discard("A")
    if "B" in t and not g(r, "ret_12m", 0) <= -0.2:
        t.discard("B")
    return t


VERSIONS = {"v1": v1, "v2": v2}
EXPLORE = ("2018", "2019", "2020", "2021", "2022")
HOLDOUT = ("2023-06", "2023-12", "2024-06", "2024-12", "2025-06")


def load(path):
    return json.load(gzip.open(path, "rt"))


def period(data, which):
    if which == "explore":
        return [x for x in data if x["start"][:4] in EXPLORE]
    if which == "holdout":
        return [x for x in data if x["start"][:7] in HOLDOUT]
    return [x for x in data if x["start"] == "2026-12-24"]


def check(data, rule, horizon="ex12"):
    out = {}
    for t in UP + DOWN:
        per_start, allv = [], []
        for x in data:
            vals = [r[horizon] for r in x["rows"].values() if r.get(horizon) is not None and t in rule(r)]
            if vals:
                per_start.append(round(mean(vals), 2))
            allv += vals
        if not allv:
            out[t] = dict(n=0)
            continue
        good = sum(v > 0 for v in allv) if t in UP else sum(v < 0 for v in allv)
        ok = (mean(allv) >= 3 and good / len(allv) >= 0.55) if t in UP else mean(allv) <= -3
        out[t] = dict(name=NAMES[t], n=len(allv), mean=round(mean(allv), 2), median=round(median(allv), 2),
                      right_pct=round(100 * good / len(allv), 1), starts=per_start,
                      starts_right=sum((m > 0) if t in UP else (m < 0) for m in per_start), ok=ok)
    return out


FEATS = ("ret_12m", "ret_3m", "from_high_1y", "from_high_3y", "per", "plan_growth", "op_growth_fy", "sales_growth_fy",
         "margin_change", "q_yoy", "q_yoy_prev", "ups_12m", "turnover_oku", "listed_days")


def why(data, rule, t):
    rows = [r for x in data for r in x["rows"].values() if r.get("ex12") is not None and t in rule(r)]
    right = [r for r in rows if (r["ex12"] > 0 if t in UP else r["ex12"] < 0)]
    wrong = [r for r in rows if r not in right]
    print(f"{t} {NAMES[t]}: 当たり {len(right)} 外れ {len(wrong)}")
    for k in FEATS:
        a = [r[k] for r in right if r.get(k) is not None]
        b = [r[k] for r in wrong if r.get(k) is not None]
        if a and b:
            print(f"  {k:16s} 当たり中央値 {median(a):9.3f}  外れ中央値 {median(b):9.3f}")
    sec = {}
    for r in rows:
        s = sec.setdefault(r["sector"], [0, 0])
        s[0 if r in right else 1] += 1
    print("  業種（当たり, 外れ）:", sorted(sec.items(), key=lambda kv: -sum(kv[1]))[:12])


if __name__ == "__main__":
    path, cmd, ver = sys.argv[1:4]
    data, rule = load(path), VERSIONS[ver]
    if cmd in ("explore", "holdout"):
        for h in ("ex12", "ex6"):
            print(h, json.dumps(check(period(data, cmd), rule, h), ensure_ascii=False))
    elif cmd == "why":
        why(period(data, "explore"), rule, sys.argv[4])
    elif cmd == "now":
        rows = period(data, "now")[0]["rows"]
        codes = sys.argv[4:] or list(rows)
        for c in codes:
            r = rows.get(c if len(c) == 5 else c + "0")
            print(c, sorted(rule(r)) if r else "対象外（売買代金1億円未満など）")
