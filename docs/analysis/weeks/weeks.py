"""Stocks to hold for weeks to months: the W1 selection of protocol-v1.md against all stocks and 1306.

    cd docs/analysis/weeks
    STOCKPILOT_ROOT=/workspaces/StockPilot PYTHONPATH=../../.. python3 weeks.py build VIEWROWS EVENTROWS ROWS.json.gz
    STOCKPILOT_ROOT=/workspaces/StockPilot PYTHONPATH=../../.. python3 weeks.py explore ROWS.json.gz v1
    STOCKPILOT_ROOT=/workspaces/StockPilot PYTHONPATH=../../.. python3 weeks.py holdout ROWS.json.gz v1

VIEWROWS is the monthly table of ``type-rules/views10.py collect``; EVENTROWS the events of ``type-rules/events.py build``
(E1 investigation committees, E6 share issues). Results go to weeks-<period>-<version>.json next to this file.
"""
import gzip
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, median

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "type-rules"))
from collect import Fins, num  # noqa: E402
from events import Prices  # noqa: E402

PERIODS = {"explore": ("2018-01-01", "2022-12-31"), "holdout": ("2023-01-01", "2025-12-31")}
HORIZONS = (20, 60)
STOP = 0.92
ETF = "13060"
MIN_PICKS = 3


def gz(p):
    return json.loads(gzip.open(p).read())


def roe_of(fins, code, day):
    reps = [r for r in fins.reports.get(code, []) if r.get("CurPerType") == "FY" and r["DiscDate"] <= str(day)]
    if not reps:
        return None
    r = max(reps, key=lambda r: (r["DiscDate"], "Consolidated" in (r.get("DocType") or "")))
    if r.get("CurPerEn", "") < str(day - timedelta(days=460)):
        return None
    npv, eq = num(r.get("NP")), num(r.get("Eq"))
    return npv / eq if npv is not None and eq and eq > 0 else None


def small_range(r):
    return r.get("range20") is not None and r["range20"] <= 0.02


def w1(r):
    if not small_range(r):
        return False
    if r.get("q_loss"):
        return False
    if not (r.get("eps_f") and r["eps_f"] > 0):
        return False
    if (r.get("per") is not None and r["per"] >= 30) or (r.get("pbr") is not None and r["pbr"] >= 5):
        return False
    if (r.get("short_pct") or 0) >= 3:
        return False
    if r.get("div_a") == 0 and r.get("div_f") == 0:
        return False
    if r.get("ret_12m") is not None and r["ret_12m"] >= 0.5:
        return False
    if r.get("event12"):
        return False
    if r.get("roe") is None or r["roe"] < 0.10:
        return False
    if r.get("q_yoy") is None or r["q_yoy"] <= 0:
        return False
    if r.get("downs"):
        return False
    if r.get("margin_change") is None or r["margin_change"] <= 0:
        return False
    return True


def outcomes(prices, p, codes):
    """{code: {H: (with stop, without stop, stop touched)}} and {H: 1306 return} from the next session's open."""
    t = prices.di.get(p)
    if t is None or t + 1 >= len(prices.sessions):
        return {}, {}
    e = t + 1
    etf = {}
    je = prices.ci.get(ETF)
    out = {c: {} for c in codes}
    js = [prices.ci.get(c) for c in codes]
    for h in HORIZONS:
        x = e + h - 1
        if x >= len(prices.sessions):
            continue
        if je is not None and not np.isnan(prices.o[e, je]) and not np.isnan(prices.c[x, je]):
            etf[h] = float(prices.c[x, je] / prices.o[e, je] - 1)
        for c, j in zip(codes, js):
            if j is None:
                continue
            op, last = prices.o[e, j], prices.c[x, j]
            if np.isnan(op) or np.isnan(last):
                continue
            stop = op * STOP
            lows, opens = prices.l[e:x + 1, j], prices.o[e:x + 1, j]
            hit = np.where(lows <= stop)[0]
            plain = float(last / op - 1)
            if len(hit):
                k = hit[0]
                exit_ = opens[k] if not np.isnan(opens[k]) and opens[k] < stop else stop
                out[c][h] = (float(exit_ / op - 1), plain, True)
            else:
                out[c][h] = (plain, plain, False)
    return out, etf


def build(view_path, event_path, out_path):
    points = gz(view_path)
    events = {}
    for r in gz(event_path):
        if r["kind"] in ("E1", "E6"):
            events.setdefault(r["code"], []).append(r["day"])
    prices = Prices()
    fins = Fins()
    rows = []
    for pt in points:
        p = date.fromisoformat(pt["start"])
        fins.upto(p)
        year_ago = str(p - timedelta(days=365))
        codes = list(pt["rows"])
        res, etf = outcomes(prices, p, codes)
        for c in codes:
            r = dict(pt["rows"][c])
            r["roe"] = roe_of(fins, c, p)
            r["margin_change"] = fins.facts(c, p).get("margin_change")
            r["event12"] = any(year_ago <= d <= str(p) for d in events.get(c, ()))
            rows.append(dict(start=str(p), code=c, small=small_range(r), w1=w1(r), range20=r.get("range20"),
                             out={str(h): v for h, v in res.get(c, {}).items()}, etf={str(h): v for h, v in etf.items()}))
    with gzip.open(out_path, "wt") as fh:
        json.dump(rows, fh)
    print("saved", len(rows), "rows,", sum(r["w1"] for r in rows), "W1")


def stats(rows, h):
    """Month-weighted mean excess against 1306 and pooled rates, with the stop."""
    by = {}
    for r in rows:
        o, e = r["out"].get(h), r["etf"].get(h)
        if o is None or e is None:
            continue
        by.setdefault(r["start"], []).append((o[0], o[1], o[2], e))
    if not by:
        return dict(n=0)
    flat = [v for vs in by.values() for v in vs]
    ex = [v[0] - v[3] for v in flat]
    return dict(
        n=len(flat), months=len(by),
        excess_month_mean=round(100 * mean(mean(v[0] - v[3] for v in vs) for vs in by.values()), 2),
        excess_median=round(100 * median(ex), 2),
        stop_pct=round(100 * sum(v[2] for v in flat) / len(flat), 1),
        win_pct=round(100 * sum(v[0] > 0 for v in flat) / len(flat), 1),
        beat_etf_pct=round(100 * sum(x > 0 for x in ex) / len(ex), 1),
        mean_return=round(100 * mean(v[0] for v in flat), 2),
        excess_month_mean_no_stop=round(100 * mean(mean(v[1] - v[3] for v in vs) for vs in by.values()), 2),
        etf_month_mean=round(100 * mean(vs[0][3] for vs in by.values()), 2),
    )


def run(which, rows_path, version):
    a, b = PERIODS[which]
    rows = [r for r in gz(rows_path) if a <= r["start"] <= b]
    count = {}
    for r in rows:
        if r["w1"]:
            count[r["start"]] = count.get(r["start"], 0) + 1
    ok = {m for m, n in count.items() if n >= MIN_PICKS}
    w = [r for r in rows if r["w1"] and r["start"] in ok]
    top = []
    for m in ok:
        top += sorted((r for r in w if r["start"] == m), key=lambda r: r["range20"])[:10]
    months = sorted({r["start"] for r in rows})
    groups = {"G0 全銘柄": rows, "G1 値動きが小さいだけ": [r for r in rows if r["small"]], "W1": w, "W1 の10銘柄（参考）": top}
    out = dict(period=which, version=version, span=[a, b], months=len(months),
               w1_months_skipped=len([m for m in months if m not in ok]),
               w1_per_month_median=median(count.get(m, 0) for m in months), groups={})
    for name, g in groups.items():
        out["groups"][name] = {h: stats(g, str(h)) for h in HORIZONS}
    s60, g60 = out["groups"]["W1"][60], out["groups"]["G0 全銘柄"][60]
    beat = s60.get("excess_month_mean") is not None and s60["excess_month_mean"] >= 0
    fewer = s60.get("stop_pct") is not None and s60["stop_pct"] <= g60["stop_pct"] - 5
    out["verdict"] = ("使える" if beat and fewer else "大きな負けは減るが、1306 に勝たない" if fewer
                      else "1306 には勝つが、大きな負けは減らない" if beat else "使えない")
    path = HERE / f"weeks-{which}-{version}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        run(sys.argv[1], sys.argv[2], sys.argv[3])
