"""Type A narrowed by four viewpoints and the 0.5% revision count (protocol-views.md).

    python views.py ROWS.json.gz explore      # 2018-06 .. 2022-12
    python views.py ROWS.json.gz holdout      # 2023-06 .. 2025-06, once
ROWS is collect.py's output.
"""
import json
import sys
from pathlib import Path
from statistics import mean, median

from rules import EXPLORE, HOLDOUT, load, v1


def a05(r):
    return "A" in v1(dict(r, ups_12m=r.get("ups_12m_05"), downs_12m=r.get("downs_12m_05")))


def views(r, top100):
    a = "A" in v1(r)
    per = r.get("per")
    out = {"A": a, "A05": a05(r)}
    out["プロ"] = a and per is not None and per <= 15 and bool(r.get("div_up"))
    out["初心者"] = a and top100
    out["懐疑派"] = a and not ((r.get("from_high_1y") is not None and r["from_high_1y"] <= -0.4)
                             or (r.get("ret_12m") is not None and r["ret_12m"] >= 1.0) or (per is not None and per >= 30))
    out["短期"] = a and r.get("range20") is not None and r["range20"] <= 0.03
    return out


def stats(rows):
    s = dict(n=len(rows))
    for k in ("ex12", "ex6", "ex3"):
        v = [r[k] for r in rows if r.get(k) is not None]
        if v:
            s[k] = dict(mean=round(mean(v), 2), median=round(median(v), 2), above=round(100 * sum(x > 0 for x in v) / len(v)),
                        n=len(v))
    t = [r["touch3"] for r in rows if r.get("touch3") is not None]
    s["touch3"] = round(100 * sum(t) / len(t), 1) if t else None
    return s


def run(path, which):
    data = load(path)
    if which == "explore":
        data = [x for x in data if x["start"][:4] in EXPLORE]
    else:
        data = [x for x in data if x["start"][:7] in HOLDOUT]
    groups = {k: [] for k in ("全体", "A", "A05", "プロ", "初心者", "懐疑派", "短期")}
    for x in data:
        top = set(sorted(x["rows"], key=lambda c: -(x["rows"][c].get("turnover_oku") or 0))[:100])
        for c, r in x["rows"].items():
            groups["全体"].append(r)
            for k, hit in views(r, c in top).items():
                if hit:
                    groups[k].append(r)
    s = {k: stats(v) for k, v in groups.items()}
    a = s["A"]
    verdict = {}
    for k in ("A05", "プロ", "初心者", "懐疑派"):
        e = s[k].get("ex12")
        verdict[k] = None if s[k]["n"] < 30 or not e else bool(
            e["mean"] >= 3 and e["median"] >= 0 and e["mean"] > a["ex12"]["mean"])
    t = s["短期"]["touch3"]
    verdict["短期"] = None if s["短期"]["n"] < 30 or t is None else bool(
        t <= a["touch3"] - 5 and t <= s["全体"]["touch3"])
    out = dict(period=which, starts=[x["start"] for x in data], summary=s, verdict=verdict)
    Path(__file__).with_name(f"views-{which}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    for k, v in s.items():
        print(k, v)
    print("verdict", verdict)


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2])
