"""Ten views that sort stocks into classes, and where big losses gather (protocol-views10.md).

    python views10.py collect ROWS.json.gz          # month ends 2018-01 .. 2025-12, facts and outcomes
    python views10.py explore ROWS.json.gz v1       # 2018-01 .. 2022-12
    python views10.py holdout ROWS.json.gz v1       # 2023-01 .. 2025-12, once per version
    python views10.py combos-holdout ROWS.json.gz v1  # the three pairs picked on the explore period, once
"""
import gzip
import json
import os
import sys
from collections import deque
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
sys.path.insert(0, str(HERE))
from stockpilot import swing_data  # noqa: E402
from stockpilot.valuation import add_months  # noqa: E402
from collect import Fins, num  # noqa: E402

MIN_YEN = 1e8
PERIODS = {"explore": (2018, 2022), "holdout": (2023, 2025)}
MIN_N = 300
SHORT_DAYS = 90
MARGIN_LAG = 7

CYCLICAL = {"1050", "3150", "3200", "3300", "3350", "3400", "3450", "3500", "3550", "3600", "3650", "3700", "3750",
            "5100", "6050"}
DEFENSIVE = {"3050", "3250", "4050", "5050"}
FINANCE = {"7050", "7100", "7150", "7200", "8050"}


def gz(p):
    return json.loads(gzip.open(p).read())


def daily_files(kind):
    return sorted((ROOT / "data" / "supply" / kind).glob("*.json.gz"))


def bps_of(fins, c, day):
    best = None
    for r in fins.reports.get(c, []):
        if r["DiscDate"] <= str(day) and num(r.get("BPS")) is not None:
            if best is None or r["DiscDate"] >= best[0]:
                best = (r["DiscDate"], num(r.get("BPS")))
    return best[1] if best else None


def collect(out_path):
    sessions = [date.fromisoformat(d) for d in json.loads((ROOT / "data" / "swing" / "sessions.json").read_text())]
    index = {s: i for i, s in enumerate(sessions)}
    points = []
    for y in range(2018, 2026):
        for m in range(1, 13):
            inside = [s for s in sessions if (s.year, s.month) == (y, m)]
            if inside:
                points.append(inside[-1])
    entry = {p: sessions[index[p] + 1] for p in points}
    window = {p: sessions[index[p] + 1:index[p] + 4] for p in points}
    exit12 = {}
    for p in points:
        t = add_months(entry[p], 12)
        if t <= sessions[-1]:
            exit12[p] = max(d for d in sessions if d <= t)
    need_low = {}
    for p, w in window.items():
        for d in w:
            need_low.setdefault(d, []).append(p)
    entry_of = {v: k for k, v in entry.items()}
    exit_days = {}
    for p, d in exit12.items():
        exit_days.setdefault(d, []).append(p)

    _, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=date(2016, 12, 1))
    fins = Fins()
    hist, turn, raw, rng = {}, {}, {}, {}
    shorts = {}  # code -> {holder: (stamp, ratio, disc)}
    short_files, si = daily_files("short_positions"), 0
    margin_files = [f for f in daily_files("margin") if f.stat().st_size > 100]  # weekly; other days are empty
    snaps, opens, lows, closes12 = {}, {}, {}, {}
    for d, rows in bars():
        for c, b in rows.items():
            if b[3]:
                hist.setdefault(c, deque(maxlen=251)).append(b[3])
                turn.setdefault(c, deque(maxlen=80)).append(b[5] or 0)
                raw[c] = b[6]
                if b[1] and b[2]:
                    rng.setdefault(c, deque(maxlen=20)).append((b[1] - b[2]) / b[3])
        if d in entry_of:
            opens[entry_of[d]] = {c: b[0] for c, b in rows.items() if b[0]}
        for p in need_low.get(d, ()):
            for c, b in rows.items():
                if b[2]:
                    lows.setdefault(p, {}).setdefault(c, []).append(b[2])
        for p in exit_days.get(d, ()):
            closes12[p] = {c: hist[c][-1] for c in hist}
        if d not in entry:
            continue
        # point day: facts known by the close of d
        fins.upto(d)
        while si < len(short_files) and short_files[si].name[:10] < str(d):
            for r in gz(short_files[si]):
                key = (r.get("SSName"), r.get("DICName"), r.get("FundName"))
                stamp = (r["DiscDate"], r["CalcDate"])
                h = shorts.setdefault(r["Code"], {})
                if key not in h or stamp >= h[key][0]:
                    h[key] = (stamp, num(r.get("ShrtPosToSO")) or 0.0, r["DiscDate"])
            si += 1
        cut = str(d - timedelta(days=SHORT_DAYS))
        mcut = str(d - timedelta(days=MARGIN_LAG))
        mfile = max((f for f in margin_files if f.name[:10] <= mcut), default=None)
        margin = {r["Code"]: num(r.get("LongVol")) for r in gz(mfile)} if mfile else {}
        s33 = gz(ROOT / "data" / "supply" / "sector33" / f"{d:%Y-%m}.json.gz")
        market = masters.get(f"{d:%Y-%m}", {})
        snap = {}
        for c in rows:
            if c not in market or s33.get(c) in (None, "9999") or len(turn.get(c, ())) < 20:
                continue
            t = list(turn[c])
            avg20 = sum(t[-20:]) / 20
            if avg20 < MIN_YEN:
                continue
            h = list(hist[c])
            f = fins.facts(c, d)
            price = raw.get(c)
            bps = bps_of(fins, c, d)
            r = dict(
                sector=s33[c],
                op_growth_fy=f.get("op_growth_fy"), q_yoy=f.get("q_yoy"), q_loss=f.get("q_loss"),
                ups=f.get("ups_12m"), downs=f.get("downs_12m"),
                per=price / f["eps_f"] if f.get("eps_f") and f["eps_f"] > 0 and price else None,
                eps_f=f.get("eps_f"),
                pbr=price / bps if bps and bps > 0 and price else None,
                ret_12m=h[-1] / h[-251] - 1 if len(h) >= 251 else None,
                from_high=h[-1] / max(h[-250:]) - 1 if len(h) >= 250 else None,
                range20=sum(rng[c]) / len(rng[c]) if rng.get(c) else None,
                turn_ratio=(avg20 / (sum(t[:60]) / 60)) if len(t) == 80 and sum(t[:60]) > 0 else None,
                short_pct=100 * sum(v[1] for v in shorts.get(c, {}).values() if v[2] >= cut),
                margin_days=(margin[c] / (avg20 / price)) if margin.get(c) is not None and price else None,
                div_a=fins.div_actual.get(c), div_f=fins.div_forecast.get(c),
            )
            snap[c] = r
        snaps[d] = snap
    out = []
    for p in points:
        op = opens.get(p, {})
        rows = {}
        ret12 = {}
        if p in closes12:
            cl = closes12[p]
            ret12 = {c: cl[c] / op[c] - 1 for c in snaps[p] if c in op and c in cl}
            by = {}
            for c, v in ret12.items():
                by.setdefault(snaps[p][c]["sector"], []).append(v)
            avg = {k: sum(v) / len(v) for k, v in by.items()}
            ret12 = {c: round(100 * (v - avg[snaps[p][c]["sector"]]), 2) for c, v in ret12.items()}
        for c, r in snaps[p].items():
            lw = lows.get(p, {}).get(c, [])
            touch = min(lw) <= op[c] * 0.97 if c in op and len(lw) == 3 else None
            rows[c] = dict(r, touch3=touch, ex12=ret12.get(c))
        out.append(dict(start=str(p), rows=rows))
    with gzip.open(out_path, "wt") as fh:
        json.dump(out, fh)
    print("saved", out_path, len(out), "points", sum(len(x["rows"]) for x in out), "rows")


def between(x, lo, hi):
    return x is not None and lo <= x < hi


def v1(r):
    """The ten views of protocol-views10.md, version 1: {view: class}."""
    out = {}
    q = r.get("q_yoy")
    if r.get("q_loss"):
        out["1 業績の段階"] = "赤字"
    elif q is None:
        out["1 業績の段階"] = "不明"
    elif q < -0.1:
        out["1 業績の段階"] = "悪化中"
    elif q > 0.1:
        g = r.get("op_growth_fy")
        out["1 業績の段階"] = "回復中" if g is not None and g < 0 else "伸びている"
    else:
        out["1 業績の段階"] = "安定"
    u, dn = r.get("ups") or 0, r.get("downs") or 0
    out["2 予想の変化"] = "両方" if u and dn else "下方修正あり" if dn else "上方修正あり" if u else "変化なし"
    per, pbr = r.get("per"), r.get("pbr")
    if not (r.get("eps_f") and r["eps_f"] > 0):
        out["3 割安さ"] = "測れない"
    elif (per is not None and per >= 30) or (pbr is not None and pbr >= 5):
        out["3 割安さ"] = "割高"
    elif (per is not None and per < 12) or (pbr is not None and pbr < 0.8):
        out["3 割安さ"] = "割安"
    else:
        out["3 割安さ"] = "普通"
    m = r.get("ret_12m")
    out["4 株価の勢い"] = ("不明" if m is None else "大きく上げた" if m >= 0.5 else "上げた" if m >= 0.15
                        else "横ばい" if m > -0.15 else "下げた")
    h = r.get("from_high")
    out["5 高値からの位置"] = ("不明" if h is None else "高値の近く" if h >= -0.05 else "中間" if h > -0.2
                          else "下がった" if h > -0.4 else "大きく崩れた")
    out["6 値動きの荒さ"] = range_class(r.get("range20"))
    t = r.get("turn_ratio")
    out["7 売買の集まり方"] = ("不明" if t is None else "急増" if t >= 2 else "増えた" if t >= 1.3
                          else "普通" if t >= 0.7 else "減った")
    md = r.get("margin_days")
    out["8 需給"] = ("空売りが多い" if (r.get("short_pct") or 0) >= 3 else
                   "信用の買いが多い" if md is not None and md >= 10 else "少ない")
    a, f = r.get("div_a"), r.get("div_f")
    if a is None or f is None:
        out["9 還元"] = "不明"
    elif a == 0 and f == 0:
        out["9 還元"] = "無配"
    else:
        out["9 還元"] = "増配" if f > a else "減配" if f < a else "据え置き"
    s = r["sector"]
    out["10 業種の性格"] = ("景気に敏感" if s in CYCLICAL else "守り" if s in DEFENSIVE
                         else "金利・金融" if s in FINANCE else "内需その他")
    return out


def range_class(x):
    if x is None:
        return "不明"
    return "小さい" if x <= 0.02 else "やや小さい" if x <= 0.03 else "やや大きい" if x <= 0.045 else "大きい"


VERSIONS = {"v1": v1}


def rates(rows):
    t = [r["touch3"] for r in rows if r.get("touch3") is not None]
    e = [r["ex12"] for r in rows if r.get("ex12") is not None]
    return dict(n=len(rows),
                touch3=round(100 * sum(t) / len(t), 1) if t else None,
                big12=round(100 * sum(x <= -30 for x in e) / len(e), 1) if e else None,
                n12=len(e),
                ex12_mean=round(mean(e), 2) if e else None, ex12_median=round(median(e), 2) if e else None)


def adjusted(rows, all_rows, key):
    """Class minus all stocks of the same range band, weighted by the class's count in each band."""
    diffs, weights = [], []
    for band in ("小さい", "やや小さい", "やや大きい", "大きい"):
        mine = [r for r in rows if range_class(r.get("range20")) == band]
        base = [r for r in all_rows if range_class(r.get("range20")) == band]
        a, b = rates(mine)[key], rates(base)[key]
        if a is not None and b is not None and mine:
            diffs.append(a - b)
            weights.append(len(mine))
    return round(sum(d * w for d, w in zip(diffs, weights)) / sum(weights), 1) if weights else None


def verdict(s, base):
    if s["n"] < MIN_N or s["touch3"] is None:
        return "件数不足"
    t = s["touch3"] - base["touch3"]
    b = s["big12"]
    many = t >= 10 or (b is not None and b >= 1.5 * base["big12"] and b - base["big12"] >= 5)
    few = t <= -10 and b is not None and b <= 0.75 * base["big12"]
    return "負けが多い" if many else "負けが少ない" if few else "差が小さい"


def load_period(path, which):
    first, last = PERIODS[which]
    data = gz(path)
    return [x for x in data if first <= int(x["start"][:4]) <= last]


def run(which, path, version):
    rule = VERSIONS[version]
    data = load_period(path, which)
    all_rows, groups = [], {}
    for x in data:
        for c, r in x["rows"].items():
            r = dict(r, code=c, start=x["start"])
            all_rows.append(r)
            for view, cls in rule(r).items():
                groups.setdefault(view, {}).setdefault(cls, []).append(r)
    base = rates(all_rows)
    out = dict(period=which, version=version, points=len(data), all=base, views={})
    for view in sorted(groups, key=lambda v: int(v.split()[0])):
        out["views"][view] = {}
        for cls, rows in sorted(groups[view].items(), key=lambda kv: -len(kv[1])):
            s = rates(rows)
            s["verdict"] = verdict(s, base) if cls != "不明" else "判定しない"
            if not view.startswith("6 "):
                s["touch3_adj"] = adjusted(rows, all_rows, "touch3")
                s["big12_adj"] = adjusted(rows, all_rows, "big12")
            out["views"][view][cls] = s
    if which == "explore":
        out["combos"] = pick_combos(groups, base)
    Path(__file__).with_name(f"views10-{which}-{version}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print("all", base)
    for view, classes in out["views"].items():
        print(view)
        for cls, s in classes.items():
            print("  ", cls, s)
    if "combos" in out:
        print("combos", out["combos"])


def pick_combos(groups, base):
    cands = []
    keys = [(v, c) for v in groups for c in groups[v] if c != "不明" and len(groups[v][c]) >= MIN_N]
    ids = {(v, c): {(r["start"], r["code"]) for r in groups[v][c]} for v, c in keys}
    for (v1_, c1), (v2_, c2) in combinations(keys, 2):
        if v1_ == v2_:
            continue
        both = ids[(v1_, c1)] & ids[(v2_, c2)]
        if len(both) < MIN_N:
            continue
        rows = [r for r in groups[v1_][c1] if (r["start"], r["code"]) in both]
        s = rates(rows)
        if s["touch3"] is not None and s["touch3"] <= base["touch3"] - 10 and s["big12"] is not None:
            cands.append(dict(pair=[[v1_, c1], [v2_, c2]], **s))
    cands.sort(key=lambda x: x["big12"])
    return cands[:3]


def combos_holdout(path, version):
    rule = VERSIONS[version]
    picked = json.loads(Path(__file__).with_name(f"views10-explore-{version}.json").read_text())["combos"]
    data = load_period(path, "holdout")
    all_rows = [dict(r, code=c) for x in data for c, r in x["rows"].items()]
    base = rates(all_rows)
    res = []
    for p in picked:
        rows = [r for r in all_rows if all(rule(r)[v] == c for v, c in p["pair"])]
        s = rates(rows)
        s["verdict"] = verdict(s, base)
        res.append(dict(pair=p["pair"], **s))
    out = dict(period="holdout", version=version, all=base, combos=res)
    Path(__file__).with_name(f"views10-combos-holdout-{version}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "collect":
        collect(sys.argv[2])
    elif cmd in PERIODS:
        run(cmd, sys.argv[2], sys.argv[3])
    elif cmd == "combos-holdout":
        combos_holdout(sys.argv[2], sys.argv[3])
