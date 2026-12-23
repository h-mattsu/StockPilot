"""Per (date, code) summary of the one-minute bars, as protocol-v1 needs (docs/analysis/afternoon-entry/protocol-v1.md).

Order independent: every value is kept with the time it belongs to, so the rows need not be sorted.
Run: anvenv/bin/python summarize.py <minute dir> <codes.json> <out.parquet>
"""
import gzip
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

INF = float("inf")


def one(args):
    path, codes = args
    s = {}
    with gzip.open(path, "rt", encoding="ascii") as f:
        next(f)
        for line in f:
            code = line[17:22]
            if code not in codes:
                continue
            p = line.split(",")
            t = p[1]
            o, h, l, c = float(p[3]), float(p[4]), float(p[5]), float(p[6])
            k = (p[0], code)
            r = s.get(k)
            if r is None:
                r = s[k] = dict(t_first="99", open=None, t_last="00", close=None, t1130="00", p1130=None,
                                hi1130=-INF, lo1130=INF, t1230="99", o1230=None, lo_after1230=INF,
                                t1430="00", p1430=None, hi1430=-INF, lo1430=INF, lo_day=INF, hi_day=-INF)
            if t < r["t_first"]:
                r["t_first"], r["open"] = t, o
            if t > r["t_last"]:
                r["t_last"], r["close"] = t, c
            if l < r["lo_day"]:
                r["lo_day"] = l
            if h > r["hi_day"]:
                r["hi_day"] = h
            if t <= "11:30":
                if t >= r["t1130"]:
                    r["t1130"], r["p1130"] = t, c
                r["hi1130"] = max(r["hi1130"], h)
                r["lo1130"] = min(r["lo1130"], l)
            if t >= "12:30":
                if t < r["t1230"]:
                    r["t1230"], r["o1230"] = t, o
                if l < r["lo_after1230"]:
                    r["lo_after1230"] = l
            if t <= "14:30":
                if t >= r["t1430"]:
                    r["t1430"], r["p1430"] = t, c
                r["hi1430"] = max(r["hi1430"], h)
                r["lo1430"] = min(r["lo1430"], l)
    rows = []
    for (d, code), r in s.items():
        rows.append(dict(day=d, code=code, **{k: v for k, v in r.items() if not k.startswith("t")}))
    return rows


if __name__ == "__main__":
    root, codes_path, out = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    codes = frozenset(json.load(open(codes_path)))
    files = sorted(root.glob("*.csv.gz"))
    rows = []
    with ProcessPoolExecutor(6) as pool:
        for part, f in zip(pool.map(one, [(f, codes) for f in files]), files):
            rows += part
            print(f.name, len(part), flush=True)
    df = pd.DataFrame(rows).replace([INF, -INF], float("nan"))
    df["day"] = pd.to_datetime(df["day"])
    df.sort_values(["code", "day"]).to_parquet(out, index=False)
    print("rows", len(df))
