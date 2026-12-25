"""Could the stocks that beat their sector over 12 months be told apart beforehand? (protocol.md)

    python check.py          # explore 2018-06..2020-12 -> explore.json (finds features)
    python check.py --test   # then, once, 2021-06..2023-12 with the features explore.json found -> test.json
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

EXPLORE = [(y, m) for y in (2018, 2019, 2020) for m in (6, 12)]
TEST = [(y, m) for y in (2021, 2022, 2023) for m in (6, 12)]
MIN_YEN = 1e8
GROUP = 0.10
QUINT = 0.20
FEATURES = ("roe", "plan_growth", "sales_growth", "op_growth", "margin_change", "cfo_to_np", "equity_ratio",
            "revision", "dividend_up", "earnings_yield", "book_yield", "momentum_12_1", "momentum_6", "from_high",
            "turnover", "margin_long", "margin_ratio", "big_short")


def num(v):
    try:
        x = float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None
    return x if x is None or math.isfinite(x) else None


def gz(path):
    return json.loads(gzip.open(path).read())


def ratio(a, b):
    return a / b - 1 if a is not None and b not in (None, 0) and b > 0 else None


class Fins:
    """Statements disclosed up to a day, fed in date order."""

    def __init__(self):
        self.files = sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz"))
        self.i = 0
        self.fy = {}      # code -> [FY statements]
        self.latest = {}  # code -> latest report with a current-year forecast
        self.eqar = {}    # code -> latest equity ratio
        self.eps = {}     # code -> latest forecast EPS (current year)
        self.bps = {}
        self.shares = {}

    def upto(self, day):
        while self.i < len(self.files) and self.files[self.i].name[:10] <= str(day):
            for r in gz(self.files[self.i]):
                c, doc = r["Code"], r.get("DocType") or ""
                if "REIT" in doc:
                    continue
                if "FinancialStatements" in doc:
                    if r.get("CurPerType") == "FY":
                        self.fy.setdefault(c, []).append(r)
                    if num(r.get("EqAR")) is not None:
                        self.eqar[c] = num(r["EqAR"])
                    if num(r.get("BPS")) is not None:
                        self.bps[c] = num(r["BPS"])
                    if num(r.get("ShOutFY")):
                        self.shares[c] = num(r["ShOutFY"])
                fe = num(r.get("NxFEPS")) if r.get("CurPerType") == "FY" else num(r.get("FEPS"))
                if fe is not None:
                    self.eps[c] = fe
                fop = r.get("NxFOP") if r.get("CurPerType") == "FY" else r.get("FOP")
                fodp = r.get("NxFOdP") if r.get("CurPerType") == "FY" else r.get("FOdP")
                fy_end = r.get("NxFYEn") if r.get("CurPerType") == "FY" else r.get("CurFYEn")
                if fy_end and (num(fop) is not None or num(fodp) is not None):
                    self.latest[c] = dict(fy_end=fy_end, op=num(fop), odp=num(fodp), div=num(
                        r.get("NxFDivAnn") if r.get("CurPerType") == "FY" else r.get("FDivAnn")))
            self.i += 1

    def features(self, code, day):
        out = {}
        rows = self.fy.get(code, [])
        oldest = str(add_months(day, -15))
        rows = [r for r in rows if r.get("CurPerEn", "") >= oldest]
        if rows:
            now = max(rows, key=lambda r: (r["DiscDate"], "Consolidated" in r["DocType"]))
            prev_end = str(add_months(date.fromisoformat(now["CurPerEn"]), -12))
            prevs = [r for r in self.fy.get(code, []) if abs((date.fromisoformat(r["CurPerEn"])
                     - date.fromisoformat(prev_end)).days) <= 20]
            prev = max(prevs, key=lambda r: (r["DiscDate"], "Consolidated" in r["DocType"])) if prevs else None
            np_, eq, sales = num(now.get("NP")), num(now.get("Eq")), num(now.get("Sales"))
            op = num(now.get("OP")) if num(now.get("OP")) is not None else num(now.get("OdP"))
            use_op = num(now.get("OP")) is not None
            out["roe"] = np_ / eq if np_ is not None and eq and eq > 0 else None
            plan = num(now.get("NxFOP")) if use_op else num(now.get("NxFOdP"))
            out["plan_growth"] = ratio(plan, op)
            cfo = num(now.get("CFO"))
            out["cfo_to_np"] = cfo / np_ if cfo is not None and np_ and np_ > 0 else None
            if prev:
                p_sales = num(prev.get("Sales"))
                p_op = num(prev.get("OP")) if use_op else num(prev.get("OdP"))
                out["sales_growth"] = ratio(sales, p_sales)
                out["op_growth"] = ratio(op, p_op)
                if sales and p_sales and op is not None and p_op is not None and sales > 0 and p_sales > 0:
                    out["margin_change"] = op / sales - p_op / p_sales
            fy_end = now.get("NxFYEn")
            last = self.latest.get(code)
            if plan is not None and plan > 0 and last and last["fy_end"] == fy_end:
                latest = last["op"] if use_op else last["odp"]
                out["revision"] = ratio(latest, plan)
            elif plan is not None and plan > 0:
                out["revision"] = 0.0
            div_now = num(now.get("DivAnn"))
            div_next = last["div"] if last and last["fy_end"] == fy_end else num(now.get("NxFDivAnn"))
            if div_now and div_now > 0 and div_next is not None:
                out["dividend_up"] = div_next / div_now - 1
        out["equity_ratio"] = self.eqar.get(code)
        return out


def last_session_on_or_before(sessions, d):
    return max(s for s in sessions if s <= d)


def starts(points, sessions):
    return [last_session_on_or_before(sessions, date(y, m, 30)) for y, m in points]


def pct_rank(values):
    order = sorted(values, key=lambda c: values[c])
    n = len(order)
    return {c: (i + 0.5) / n for i, c in enumerate(order)}


def mean(xs):
    return sum(xs) / len(xs) if xs else None


def collect(points):
    """[{start, entry, exit, rows: {code: {feature..., excess}}}] for the given start points."""
    sessions_all = json.loads((ROOT / "data" / "swing" / "sessions.json").read_text())
    sessions = [date.fromisoformat(d) for d in sessions_all]
    st = starts(points, sessions)
    entry = {s: min(d for d in sessions if d > s) for s in st}
    exit_ = {s: max(d for d in sessions if d <= add_months(entry[s], 12)) for s in st}
    first = min(st) - timedelta(days=420)
    _, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=first, last=max(exit_.values()))
    fins = Fins()
    hist = {}   # code -> deque of adjusted closes (251)
    turn = {}   # code -> deque of turnovers (20)
    raw = {}
    last_close = {}
    snaps, opens, closes = {}, {}, {}
    margin_files = sorted((ROOT / "data" / "supply" / "margin").glob("*.json.gz"))
    short_files = sorted((ROOT / "data" / "supply" / "short_positions").glob("*.json.gz"))
    for d, rows in bars():
        for c, b in rows.items():
            if b[3]:
                hist.setdefault(c, deque(maxlen=251)).append(b[3])
                turn.setdefault(c, deque(maxlen=20)).append(b[5] or 0)
                raw[c] = b[6]
                last_close[c] = b[3]
        if d in st:
            fins.upto(d)
            s33 = gz(ROOT / "data" / "supply" / "sector33" / f"{d:%Y-%m}.json.gz")
            market = masters.get(f"{d:%Y-%m}", {})
            mfile = max(f for f in margin_files if f.name[:10] <= str(d))
            margin = {r["Code"]: r for r in gz(mfile)}
            big = {}
            for f in short_files:
                if str(d - timedelta(days=90)) < f.name[:10] <= str(d):
                    for r in gz(f):
                        v = num(r.get("ShrtPosToSO"))
                        if v is not None:
                            big[r["Code"]] = max(big.get(r["Code"], 0), v)
            snap = {}
            for c in rows:
                if c not in market or s33.get(c) in (None, "9999") or c not in hist or len(turn[c]) < 20:
                    continue
                if mean(turn[c]) < MIN_YEN:
                    continue
                h = list(hist[c])
                f = fins.features(c, d)
                price = raw.get(c)
                eps, bps = fins.eps.get(c), fins.bps.get(c)
                f["earnings_yield"] = eps / price if eps is not None and price else None
                f["book_yield"] = bps / price if bps is not None and price else None
                f["momentum_12_1"] = h[-6] / h[0] - 1 if len(h) >= 251 else None
                f["momentum_6"] = h[-1] / h[-121] - 1 if len(h) >= 121 else None
                f["from_high"] = h[-1] / max(h) - 1 if len(h) >= 251 else None
                f["turnover"] = math.log10(mean(turn[c]))
                m = margin.get(c)
                long_, short_ = (num(m.get("LongVol")), num(m.get("ShrtVol"))) if m else (None, None)
                shares = fins.shares.get(c)
                f["margin_long"] = long_ / shares if long_ is not None and shares else None
                f["margin_ratio"] = long_ / short_ if long_ is not None and short_ else None
                f["big_short"] = big.get(c, 0.0)
                snap[c] = dict(f, sector=s33[c])
            snaps[d] = snap
        for s in st:
            if d == entry[s]:
                opens[s] = {c: b[0] for c, b in rows.items() if b[0]}
            if d == exit_[s]:
                closes[s] = dict(last_close)
    out = []
    for s in st:
        snap = snaps[s]
        ret = {c: closes[s][c] / opens[s][c] - 1 for c in snap if c in opens[s] and c in closes[s]}
        by = {}
        for c, r in ret.items():
            by.setdefault(snap[c]["sector"], []).append(r)
        sec = {k: mean(v) for k, v in by.items()}
        rows = {c: dict(snap[c], excess=round((ret[c] - sec[snap[c]["sector"]]) * 100, 3)) for c in ret}
        out.append(dict(start=str(s), entry=str(entry[s]), exit=str(exit_[s]), rows=rows))
    return out


def spread(rows, feat):
    vals = {c: r[feat] for c, r in rows.items() if r.get(feat) is not None}
    if len(vals) < 50:
        return None
    order = sorted(vals, key=lambda c: vals[c])
    k = int(len(order) * QUINT)
    return mean([rows[c]["excess"] for c in order[-k:]]) - mean([rows[c]["excess"] for c in order[:k]])


def groups(rows, feat):
    """Mean percentile of the feature among the top / bottom 10% by excess."""
    vals = {c: r[feat] for c, r in rows.items() if r.get(feat) is not None}
    if len(vals) < 50:
        return None, None
    pr = pct_rank(vals)
    order = sorted(rows, key=lambda c: rows[c]["excess"])
    k = int(len(order) * GROUP)
    top = [pr[c] for c in order[-k:] if c in pr]
    bot = [pr[c] for c in order[:k] if c in pr]
    return mean(top), mean(bot)


def explore():
    data = collect(EXPLORE)
    table = {}
    for feat in FEATURES:
        sp = [spread(x["rows"], feat) for x in data]
        gr = [groups(x["rows"], feat) for x in data]
        got = [v for v in sp if v is not None]
        mu = mean(got)
        pos, neg = sum(v > 0 for v in got), sum(v < 0 for v in got)
        found = len(got) == 6 and max(pos, neg) >= 5 and abs(mu) >= 3
        table[feat] = dict(spread_pt=[None if v is None else round(v, 2) for v in sp], mean_pt=round(mu, 2),
                           positive=pos, negative=neg, found=found, sign=1 if mu > 0 else -1,
                           top10_pctile=[None if g[0] is None else round(g[0], 3) for g in gr],
                           bottom10_pctile=[None if g[1] is None else round(g[1], 3) for g in gr])
    sizes = [dict(start=x["start"], entry=x["entry"], exit=x["exit"], n=len(x["rows"])) for x in data]
    found = {f: t["sign"] for f, t in table.items() if t["found"]}
    (HERE / "explore.json").write_text(json.dumps(dict(protocol="protocol.md", points=sizes, features=table,
                                                       found=found), ensure_ascii=False, indent=1) + "\n")
    for f, t in table.items():
        print(f"{f:15s} 平均 {t['mean_pt']:+6.2f} プラス {t['positive']} マイナス {t['negative']} "
              f"{'見つかった' if t['found'] else ''}  {t['spread_pt']}")
    print("見つかった:", found)


def test():
    found = json.loads((HERE / "explore.json").read_text())["found"]
    if not found:
        raise SystemExit("見つかった指標がないので、確かめる期間は計算しない（protocol.md）")
    data = collect(TEST)
    res = []
    for x in data:
        rows = x["rows"]
        ranks = {f: pct_rank({c: r[f] for c, r in rows.items() if r.get(f) is not None}) for f in found}
        score = {}
        for c in rows:
            got = [(ranks[f][c] if s > 0 else 1 - ranks[f][c]) for f, s in found.items() if c in ranks[f]]
            if len(got) * 2 >= len(found):
                score[c] = mean(got)
        order = sorted(score, key=lambda c: -score[c])
        top = order[:int(len(order) * GROUP)]
        res.append(dict(start=x["start"], exit=x["exit"], n=len(score), top_n=len(top),
                        top_excess_pt=round(mean([rows[c]["excess"] for c in top]), 2),
                        all_excess_pt=round(mean([rows[c]["excess"] for c in score]), 2)))
    vals = [r["top_excess_pt"] for r in res]
    verdict = dict(positive=sum(v > 0 for v in vals), mean_pt=round(mean(vals), 2))
    verdict["worked"] = verdict["positive"] >= 5 and verdict["mean_pt"] >= 3
    (HERE / "test.json").write_text(json.dumps(dict(protocol="protocol.md", found=found, points=res,
                                                    verdict=verdict), ensure_ascii=False, indent=1) + "\n")
    for r in res:
        print(r)
    print(verdict)


if __name__ == "__main__":
    test() if "--test" in sys.argv[1:] else explore()
