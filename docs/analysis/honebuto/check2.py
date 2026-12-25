"""Among well-run companies, did those in the Basic Policy's top sectors beat those elsewhere? (protocol-2.md)

    python check2.py TEXT_DIR   # 2017-2021 -> result-2.json
"""
import gzip
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check  # noqa: E402
from check import DECIDED, MONTHS, MIN_YEN, ROOT, YEARS, pct, picks, scores, sectors, swing_data  # noqa: E402
from stockpilot.valuation import add_months  # noqa: E402

GOOD_SHARE = 0.2
MAX_AGE_MONTHS = 15


def num(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def fy_reports(last_day):
    """{code: [report, ...]} of full-year statements disclosed up to ``last_day`` (date order)."""
    out = {}
    for f in sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz")):
        if f.name[:10] > str(last_day):
            break
        for r in json.loads(gzip.open(f).read()):
            if r.get("CurPerType") == "FY" and "FinancialStatements" in (r.get("DocType") or ""):
                out.setdefault(r["Code"], []).append(r)
    return out


def measures(reports, day):
    """{code: (roe, plan_growth)} from the latest full-year statement disclosed before ``day``."""
    out = {}
    oldest = str(add_months(day, -MAX_AGE_MONTHS))
    for code, rows in reports.items():
        rows = [r for r in rows if r["DiscDate"] < str(day) and r.get("CurPerEn", "") >= oldest]
        if not rows:
            continue
        r = max(rows, key=lambda r: (r["DiscDate"], "Consolidated" in r["DocType"]))
        np_, eq = num(r.get("NP")), num(r.get("Eq"))
        op, fop = num(r.get("OP")), num(r.get("NxFOP"))
        if op is None or fop is None:
            op, fop = num(r.get("OdP")), num(r.get("NxFOdP"))
        if None in (np_, eq, op, fop) or np_ <= 0 or eq <= 0 or op <= 0:
            continue
        out[code] = (np_ / eq, fop / op - 1)
    return out


def percentiles(values):
    order = sorted(values, key=lambda c: values[c])
    n = len(order)
    return {c: (i + 0.5) / n for i, c in enumerate(order)}


def mean(xs):
    return round(sum(xs) / len(xs), 2) if xs else None


def main(text_dir):
    years = YEARS
    texts = {y: (Path(text_dir) / f"{y}.txt").read_text() for y in (min(years) - 1,) + years}
    sc = {y: scores(t) for y, t in texts.items()}
    chosen = {y: dict(zip(("level", "rise"), picks(sc[y], sc[y - 1])[:2])) for y in years}
    reports = fy_reports(max(DECIDED[y] for y in years))
    sessions, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=min(DECIDED[y] for y in years))
    plan = {}
    for y in years:
        entry = min(d for d in sessions if d > DECIDED[y])
        plan[y] = (entry, {m: max(d for d in sessions if d <= add_months(entry, m)) for m in MONTHS})
    last_needed = max(e for _, ex in plan.values() for e in ex.values())
    wanted = {DECIDED[y] for y in years} | {e for e, _ in plan.values()}
    exit_days = {e for _, ex in plan.values() for e in ex.values()}
    snap, last_close = {}, {}
    for d, rows in bars():
        if d > last_needed:
            break
        for c, b in rows.items():
            if b[3]:
                last_close[c] = b[3]
        if d in wanted:
            snap[d] = rows
        if d in exit_days:
            snap[("close", d)] = dict(last_close)
    table, detail = {}, {}
    for y in years:
        day, (entry, exits) = DECIDED[y], plan[y]
        s33, market = sectors(day), masters.get(f"{day:%Y-%m}", {})
        names = [c for c, b in snap[day].items()
                 if c in market and s33.get(c) not in (None, "9999") and (b[5] or 0) >= MIN_YEN
                 and c in snap[entry] and snap[entry][c][0]]
        m_ = {c: v for c, v in measures(reports, day).items() if c in names}
        p_roe = percentiles({c: v[0] for c, v in m_.items()})
        p_gr = percentiles({c: v[1] for c, v in m_.items()})
        comp = {c: (p_roe[c] + p_gr[c]) / 2 for c in m_}
        good = sorted(comp, key=lambda c: (-comp[c], c))[:round(len(comp) * GOOD_SHARE)]
        row = {"universe": len(names), "measured": len(m_), "good": len(good)}
        for m, ex in exits.items():
            closes = snap[("close", ex)]
            ret = {c: pct(closes[c], snap[entry][c][0]) for c in names if c in closes}
            cell = {"all_pct": mean(list(ret.values())), "good_pct": mean([ret[c] for c in good if c in ret])}
            cell["good_minus_all_pt"] = round(cell["good_pct"] - cell["all_pct"], 2)
            for how in ("level", "rise"):
                inside = [ret[c] for c in good if c in ret and s33[c] in chosen[y][how]]
                outside = [ret[c] for c in good if c in ret and s33[c] not in chosen[y][how]]
                a, b = mean(inside), mean(outside)
                cell[how] = {"in_pct": a, "in_n": len(inside), "out_pct": b, "out_n": len(outside),
                             "diff_pt": None if a is None or b is None else round(a - b, 2)}
            row[m] = cell
        table[y] = row
        detail[y] = {"good": [[c, s33[c], round(m_[c][0], 3), round(m_[c][1], 3)] for c in good]}
    verdict = {}
    for m in MONTHS:
        for how in ("level", "rise"):
            ds = [table[y][m][how]["diff_pt"] for y in years if table[y][m][how]["diff_pt"] is not None]
            mu = round(sum(ds) / len(ds), 2)
            wins = sum(d > 0 for d in ds)
            verdict[f"{how}_{m}m"] = {"years_positive": wins, "years": len(ds), "mean_diff_pt": mu,
                                      "promising": m == 12 and wins >= 4 and mu >= 3}
        gm = [table[y][m]["good_minus_all_pt"] for y in years]
        verdict[f"good_vs_all_{m}m"] = {"years_positive": sum(g > 0 for g in gm), "mean_pt": round(sum(gm) / len(gm), 2)}
    (HERE / "result-2.json").write_text(json.dumps(
        {"protocol": "protocol-2.md", "exploratory": True, "chosen": chosen, "table": table, "verdict": verdict,
         "good_companies": detail}, ensure_ascii=False, indent=1, default=str) + "\n")
    for y in years:
        r = table[y]
        print(y, f"対象 {r['universe']} 測れた {r['measured']} うまい会社 {r['good']}")
        for m in MONTHS:
            c = r[m]
            print(f"  {m}か月 全体 {c['all_pct']:+.1f} うまい会社 {c['good_pct']:+.1f}"
                  f" | 量: 骨太 {c['level']['in_pct']:+.1f}({c['level']['in_n']}) それ以外 {c['level']['out_pct']:+.1f}({c['level']['out_n']}) 差 {c['level']['diff_pt']:+.1f}"
                  f" | 増え方: 骨太 {c['rise']['in_pct']:+.1f}({c['rise']['in_n']}) それ以外 {c['rise']['out_pct']:+.1f}({c['rise']['out_n']}) 差 {c['rise']['diff_pt']:+.1f}")
    print(json.dumps(verdict, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1])
