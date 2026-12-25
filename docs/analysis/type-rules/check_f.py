"""F "theme surge without profit" and G "surge with profit" against all stocks (protocol-f.md).

    python check_f.py explore v1      # month ends 2018-01 .. 2022-12
    python check_f.py holdout v1      # month ends 2023-01 .. 2025-12, once per version
"""
import gzip
import json
import os
import sys
from collections import deque
from datetime import date
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
sys.path.insert(0, str(HERE))
from stockpilot import swing_data  # noqa: E402
from collect import Fins  # noqa: E402

PERIODS = {"explore": (2018, 2022), "holdout": (2023, 2025)}
MIN_YEN = 1e8
HORIZONS = (5, 20, 120)


def v1(f):
    """f: ret_20, turn_ratio, q_loss, q_yoy -> "F", "G" or None."""
    if f["ret_20"] < 0.5 or f["turn_ratio"] < 3:
        return None
    backed = not f.get("q_loss") and f.get("q_yoy") is not None and f["q_yoy"] > 0
    return "G" if backed else "F"


VERSIONS = {"v1": v1}


def gz(p):
    return json.loads(gzip.open(p).read())


def run(which, version):
    rule = VERSIONS[version]
    first, last = PERIODS[which]
    sessions = [date.fromisoformat(d) for d in json.loads((ROOT / "data" / "swing" / "sessions.json").read_text())]
    points = []
    for y in range(first, last + 1):
        for m in range(1, 13):
            inside = [s for s in sessions if (s.year, s.month) == (y, m)]
            if inside:
                points.append(inside[-1])
    index = {s: i for i, s in enumerate(sessions)}
    need = {}  # day -> list of (point, role)
    for p in points:
        e = index[p] + 1
        for k in range(3):
            need.setdefault(sessions[e + k], []).append((p, "low", k))
        need.setdefault(sessions[e], []).append((p, "open", 0))
        for h in HORIZONS:
            need.setdefault(sessions[e + h - 1], []).append((p, "close", h))
    start = sessions[max(0, index[points[0]] - 100)]
    end = sessions[index[points[-1]] + max(HORIZONS) + 1]
    _, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=start, last=end)
    fins = Fins()
    close, turn = {}, {}
    snaps, opens, lows, closes = {}, {}, {}, {}
    pset = set(points)
    for d, rows in bars():
        for c, b in rows.items():
            if b[3]:
                close.setdefault(c, deque(maxlen=21)).append(b[3])
                turn.setdefault(c, deque(maxlen=80)).append(b[5] or 0)
        if d in pset:
            fins.upto(d)
            s33 = gz(ROOT / "data" / "supply" / "sector33" / f"{d:%Y-%m}.json.gz")
            market = masters.get(f"{d:%Y-%m}", {})
            snap = {}
            for c in rows:
                if c not in market or s33.get(c) in (None, "9999") or len(turn.get(c, ())) < 80 or len(close[c]) < 21:
                    continue
                t = list(turn[c])
                recent, before = mean(t[-20:]), mean(t[:60])
                if recent < MIN_YEN:
                    continue
                f = dict(ret_20=close[c][-1] / close[c][0] - 1, turn_ratio=recent / before if before > 0 else 99.0,
                         sector=s33[c])
                if f["ret_20"] >= 0.5:
                    facts = fins.facts(c, d)
                    f.update(q_loss=facts.get("q_loss"), q_yoy=facts.get("q_yoy"))
                f["type"] = rule(f)
                snap[c] = f
            snaps[d] = snap
        for p, role, k in need.get(d, ()):
            if role == "open":
                opens[p] = {c: b[0] for c, b in rows.items() if b[0]}
            elif role == "low":
                for c, b in rows.items():
                    if b[2]:
                        lows.setdefault(p, {}).setdefault(c, []).append(b[2])
            else:
                closes[(p, k)] = {c: b[3] for c, b in rows.items() if b[3]}
    groups = {"F": [], "G": [], "all": []}
    per_point = {}
    for p in points:
        snap, op = snaps[p], opens[p]
        out = {}
        for h in HORIZONS:
            cl = closes[(p, h)]
            ret = {c: cl[c] / op[c] - 1 for c in snap if c in op and c in cl}
            by = {}
            for c, r in ret.items():
                by.setdefault(snap[c]["sector"], []).append(r)
            avg = {k: mean(v) for k, v in by.items()}
            out[h] = {c: 100 * (r - avg[snap[c]["sector"]]) for c, r in ret.items()}
        touch = {c: min(lows[p][c][:3]) <= op[c] * 0.97 for c in snap if c in op and len(lows[p].get(c, [])) >= 3}
        for c, f in snap.items():
            row = dict(point=str(p), code=c, touch=touch.get(c), **{f"ex{h}": out[h].get(c) for h in HORIZONS},
                       ret_20=round(f["ret_20"], 3), turn_ratio=round(f["turn_ratio"], 2), q_yoy=f.get("q_yoy"),
                       q_loss=f.get("q_loss"))
            groups["all"].append(row)
            if f["type"]:
                groups[f["type"]].append(row)
                per_point.setdefault(str(p), {"F": 0, "G": 0})[f["type"]] += 1

    def summary(rows):
        s = dict(n=len(rows))
        for h in HORIZONS:
            v = [r[f"ex{h}"] for r in rows if r[f"ex{h}"] is not None]
            if v:
                s[f"ex{h}"] = dict(mean=round(mean(v), 2), median=round(median(v), 2),
                                   below=round(100 * sum(x < 0 for x in v) / len(v)), n=len(v))
        t = [r["touch"] for r in rows if r["touch"] is not None]
        s["touch3"] = round(100 * sum(t) / len(t), 1) if t else None
        return s

    result = dict(period=which, version=version, points=len(points),
                  summary={k: summary(v) for k, v in groups.items()}, per_point=per_point,
                  cases={k: groups[k] for k in ("F", "G")})
    base = result["summary"]["all"]["touch3"]
    f = result["summary"]["F"]
    result["verdict"] = dict(
        enough=f["n"] >= 30,
        down=bool(f.get("ex120") and f["ex120"]["mean"] <= -5 and f["ex120"]["below"] >= 55),
        rough=bool(f["touch3"] is not None and base and f["touch3"] >= 1.5 * base))
    path = HERE / f"f-{which}-{version}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str) + "\n")
    print(json.dumps(dict(summary=result["summary"], verdict=result["verdict"], per_point=per_point),
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2])
