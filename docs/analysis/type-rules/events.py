"""Events outside the numbers (protocol-events.md): build them from fetched records and measure big losses after.

    python events.py build EVENTS.json.gz                 # events E1..E6 with their outcomes
    python events.py explore EVENTS.json.gz VIEWROWS v1   # base rates from views10.py's rows
    python events.py holdout EVENTS.json.gz VIEWROWS v1   # once per version
"""
import gzip
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, median

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
sys.path.insert(0, str(HERE))
from stockpilot import swing_data  # noqa: E402
from stockpilot.valuation import add_months  # noqa: E402
from collect import num  # noqa: E402
from views10 import range_class  # noqa: E402

SUPPLY = ROOT / "data" / "supply"
MIN_YEN = 1e8
MIN_N = 100
NAMES = {"E1": "不祥事の調査", "E2": "物言う株主", "E3": "TOB・子会社化（参考）", "E4": "注目の急増",
         "E5": "自社株買いをした", "E6": "増資した"}
NONE_TEXT = ("", "該当事項なし", "該当事項はありません", "なし", "該当なし", "-", "―", "－")
EXCLUDE = ("公開買付", "非公開化", "子会社化", "経営統合", "行わない", "予定はありません", "予定していない",
           "目的としない", "該当しない")
TOB_WORDS = ("公開買付", "非公開化", "子会社化")


def gz(p):
    return json.loads(gzip.open(p).read())


def code5(c):
    c = str(c).strip()
    return c if len(c) == 5 else c + "0"


# ---------- prices ----------

class Prices:
    def __init__(self):
        self.sessions = [date.fromisoformat(d) for d in json.loads((ROOT / "data" / "swing" / "sessions.json").read_text())]
        self.sessions = [s for s in self.sessions if s >= date(2016, 6, 1)]
        self.di = {s: i for i, s in enumerate(self.sessions)}
        _, bars, _, _ = swing_data.load(ROOT / "data" / "swing", first=self.sessions[0])
        codes = {}
        T, N = len(self.sessions), 8000
        self.o, self.l, self.c, self.raw, self.turn, self.rng = (np.full((T, N), np.nan, np.float32) for _ in range(6))
        for d, r in bars():
            if d not in self.di:
                continue
            t = self.di[d]
            for c, b in r.items():
                j = codes.setdefault(c, len(codes))
                if b[3]:
                    self.o[t, j], self.l[t, j], self.c[t, j] = b[0] or np.nan, b[2] or np.nan, b[3]
                    self.raw[t, j], self.turn[t, j] = b[6] or np.nan, b[5] or 0
                    if b[1] and b[2]:
                        self.rng[t, j] = (b[1] - b[2]) / b[3]
        self.ci = codes
        cs = np.nancumsum(np.nan_to_num(self.turn), axis=0)
        self.turn20 = np.full_like(self.turn, np.nan)
        self.turn20[20:] = (cs[20:] - cs[:-20]) / 20
        valid = ~np.isnan(self.rng)
        rs = np.cumsum(np.nan_to_num(self.rng), axis=0)
        vs = np.cumsum(valid, axis=0)
        self.rng20 = np.full_like(self.rng, np.nan)
        with np.errstate(invalid="ignore", divide="ignore"):
            self.rng20[20:] = (rs[20:] - rs[:-20]) / (vs[20:] - vs[:-20])
        self.sector_cache = {}

    def last_on_or_before(self, d):
        i = np.searchsorted(np.array(self.sessions, dtype="datetime64[D]"), np.datetime64(d), side="right") - 1
        return int(i)

    def sectors(self, d):
        k = f"{d:%Y-%m}"
        if k not in self.sector_cache:
            p = SUPPLY / "sector33" / f"{k}.json.gz"
            self.sector_cache[k] = gz(p) if p.exists() else {}
        return self.sector_cache[k]

    def outcome(self, code, d):
        """Features at the session on or before d, and outcomes from the next session's open."""
        j = self.ci.get(code)
        t = self.last_on_or_before(d)
        if j is None or t < 20 or t + 1 >= len(self.sessions):
            return None
        e = t + 1
        out = dict(turn20=float(self.turn20[t, j]) if not np.isnan(self.turn20[t, j]) else None,
                   range20=float(self.rng20[t, j]) if not np.isnan(self.rng20[t, j]) else None,
                   entry=str(self.sessions[e]))
        op = self.o[e, j]
        if np.isnan(op):
            return out
        if e + 2 < len(self.sessions):
            lows = self.l[e:e + 3, j]
            if not np.isnan(lows).any():
                out["touch3"] = bool(lows.min() <= op * 0.97)
        sec = self.sectors(self.sessions[t])
        my = sec.get(code)
        peers = [self.ci[c] for c, s in sec.items() if s == my and c in self.ci]
        peers = [p for p in peers if not np.isnan(self.turn20[t, p]) and self.turn20[t, p] >= MIN_YEN]
        for name, x in (("ex20", e + 19 if e + 19 < len(self.sessions) else None),
                        ("ex12", self.exit12(e))):
            if x is None or np.isnan(self.c[x, j]):
                continue
            r = self.c[x, j] / op - 1
            pr = [self.c[x, p] / self.o[e, p] - 1 for p in peers if not np.isnan(self.c[x, p]) and not np.isnan(self.o[e, p])]
            if pr:
                out[name] = round(float(100 * (r - np.mean(pr))), 2)
        return out

    def exit12(self, e):
        target = add_months(self.sessions[e], 12)
        if target > self.sessions[-1]:
            return None
        return self.last_on_or_before(target)

    def factor(self, code, d):
        j = self.ci.get(code)
        t = self.last_on_or_before(d)
        if j is None or t < 0 or np.isnan(self.raw[t, j]) or np.isnan(self.c[t, j]) or not self.c[t, j]:
            return None
        return float(self.raw[t, j] / self.c[t, j])


# ---------- events ----------

def e1():
    rows = gz(SUPPLY / "committees.json.gz")["rows"]
    return [dict(kind="E1", code=code5(r["code"]), day=r["disclosed"], note=r["kind"]) for r in rows]


def substantive(text):
    t = re.sub(r"[\s。．.、，]", "", text or "")
    if t in NONE_TEXT:
        return False
    return not (len(t) <= 20 and (t.startswith("該当") or t.startswith("特に")))


def holdings_reports():
    for p in sorted((SUPPLY / "large_holdings").glob("*.json.gz")):
        for r in gz(p):
            yield r


def e2_e3():
    out, seen_holder, seen_tob = [], {}, {}
    for r in holdings_reports():
        code, day = r.get("Code"), r.get("SubDate")
        if not code or not day:
            continue
        code = code5(code)
        for h in r.get("Hldrs") or []:
            purp, imp = (h.get("HldgPurp") or "").strip(), (h.get("ImpProp") or "").strip()
            text = purp + " " + imp
            if any(w in text for w in TOB_WORDS):
                last = seen_tob.get(code)
                if last is None or (date.fromisoformat(day) - last).days > 365:
                    out.append(dict(kind="E3", code=code, day=day, note=(h.get("HldrName") or "")[:40]))
                    seen_tob[code] = date.fromisoformat(day)
                continue
            active = substantive(imp)
            if not active or any(w in text for w in EXCLUDE):
                continue
            key = (code, h.get("HldrName"))
            last = seen_holder.get(key)
            if last is None or (date.fromisoformat(day) - last).days > 365:
                out.append(dict(kind="E2", code=code, day=day, note=(h.get("HldrName") or "")[:40]))
                seen_holder[key] = date.fromisoformat(day)
    return out


def e4(prices):
    data = gz(SUPPLY / "wiki_views.json.gz")["views"]
    out = []
    for c, titles in data.items():
        code = code5(c)
        views = defaultdict(int)
        for series in titles.values():
            for m, v in series.items():
                views[m] += v
        months = sorted(views)
        last = None
        for i, m in enumerate(months):
            prev = [views[x] for x in months[max(0, i - 12):i]]
            if len(prev) < 12 or views[m] < 5000 or views[m] < 3 * mean(prev):
                continue
            y, mo = int(m[:4]), int(m[4:6])
            end = date(y + (mo == 12), mo % 12 + 1, 1) - timedelta(days=1)
            t = prices.last_on_or_before(end)
            if t < 0:
                continue
            day = prices.sessions[t]
            if last is not None and (day - last).days <= 180:
                continue
            out.append(dict(kind="E4", code=code, day=str(day), note=f"{views[m]} / {round(mean(prev))}"))
            last = day
    return out


def e5_e6(prices):
    reps = defaultdict(dict)
    for p in sorted((SUPPLY / "fins_summary").glob("*.json.gz")):
        for r in gz(p):
            if "FinancialStatements" not in (r.get("DocType") or ""):
                continue
            sh, tr = num(r.get("ShOutFY")), num(r.get("TrShFY"))
            if not sh:
                continue
            key = r.get("CurPerEn")
            reps[r["Code"]][key] = (r["DiscDate"], sh, tr or 0.0)  # a later report of the same period replaces
    out = []
    for c, by in reps.items():
        seq = sorted(by.values())
        for (d0, s0, t0), (d1, s1, t1) in zip(seq, seq[1:]):
            if d1 < "2017-01-01":
                continue
            if abs(s1 / s0 - 1) <= 0.01 and t1 - t0 >= 0.01 * s1:
                out.append(dict(kind="E5", code=c, day=d1, note=f"{(t1 - t0) / s1:.3f}"))
            if s1 / s0 - 1 >= 0.05:
                f0, f1 = prices.factor(c, date.fromisoformat(d0)), prices.factor(c, date.fromisoformat(d1))
                if f0 and f1 and abs(f1 / f0 - 1) < 0.02:
                    out.append(dict(kind="E6", code=c, day=d1, note=f"{s1 / s0 - 1:.3f}"))
    return out


def e0():
    """Every earnings report (any quarter): one per code and disclosure day."""
    seen = set()
    for p in sorted((SUPPLY / "fins_summary").glob("*.json.gz")):
        for r in gz(p):
            if "FinancialStatements" in (r.get("DocType") or "") and r["DiscDate"] >= "2015-01-01":
                k = (r["Code"], r["DiscDate"])
                if k not in seen:
                    seen.add(k)
                    yield dict(kind="E0", code=r["Code"], day=r["DiscDate"], note="")


def build(path, kinds="E1,E2,E3,E4,E5,E6"):
    """Events of the given kinds, appended to the file when it exists (other kinds kept)."""
    kinds = kinds.split(",")
    prices = Prices()
    events = []
    if "E0" in kinds:
        events += list(e0())
    if "E1" in kinds:
        events += e1()
    if "E2" in kinds or "E3" in kinds:
        events += [e for e in e2_e3() if e["kind"] in kinds]
    if "E4" in kinds:
        events += e4(prices)
    if "E5" in kinds or "E6" in kinds:
        events += [e for e in e5_e6(prices) if e["kind"] in kinds]
    rows = [r for r in gz(path) if r["kind"] not in kinds] if Path(path).exists() else []
    for ev in events:
        o = prices.outcome(ev["code"], date.fromisoformat(ev["day"]))
        if o:
            rows.append(dict(ev, **o))
    with gzip.open(path, "wt") as fh:
        json.dump(rows, fh, ensure_ascii=False)
    from collections import Counter
    print("saved", len(rows), Counter(r["kind"] for r in rows))


# ---------- check ----------

def periods(kind):
    if kind in ("E2", "E3"):
        return {"explore": ("2021-07-01", "2023-06-30"), "holdout": ("2023-07-01", "2025-12-31")}
    return {"explore": ("2015-01-01", "2022-12-31"), "holdout": ("2023-01-01", "2025-12-31")}


def base_rates(view_rows):
    """month 'YYYY-MM' -> {band or 'all': (touch3 rate, big12 rate)}."""
    out = {}
    for x in gz(view_rows):
        groups = defaultdict(list)
        for r in x["rows"].values():
            groups["all"].append(r)
            groups[range_class(r.get("range20"))].append(r)
        m = {}
        for k, rs in groups.items():
            t = [r["touch3"] for r in rs if r.get("touch3") is not None]
            e = [r["ex12"] for r in rs if r.get("ex12") is not None]
            m[k] = (100 * sum(t) / len(t) if t else None, 100 * sum(v <= -30 for v in e) / len(e) if e else None)
        out[x["start"][:7]] = m
    return out


def summarize(rows, base):
    t = [r for r in rows if r.get("touch3") is not None]
    e = [r for r in rows if r.get("ex12") is not None]
    s = dict(n=len(rows))

    def exp(rs, i, band):
        v = [base.get(r["day"][:7], {}).get(range_class(r.get("range20")) if band else "all", (None, None))[i] for r in rs]
        v = [x for x in v if x is not None]
        return round(mean(v), 1) if v else None
    if t:
        s["touch3"] = round(100 * sum(r["touch3"] for r in t) / len(t), 1)
        s["touch3_base"], s["touch3_band"] = exp(t, 0, False), exp(t, 0, True)
    if e:
        s["big12"] = round(100 * sum(r["ex12"] <= -30 for r in e) / len(e), 1)
        s["n12"] = len(e)
        s["big12_base"], s["big12_band"] = exp(e, 1, False), exp(e, 1, True)
        s["ex12_mean"], s["ex12_median"] = round(mean(r["ex12"] for r in e), 1), round(median(r["ex12"] for r in e), 1)
    x20 = [r["ex20"] for r in rows if r.get("ex20") is not None]
    if x20:
        s["ex20_mean"], s["ex20_median"] = round(mean(x20), 2), round(median(x20), 2)
    return s


def verdict(s):
    if s["n"] < MIN_N or s.get("touch3") is None or s.get("touch3_base") is None:
        return "件数不足"
    dt = s["touch3"] - s["touch3_base"]
    b, bb = s.get("big12"), s.get("big12_base")
    many = dt >= 10 or (b is not None and bb and b >= 1.5 * bb and b - bb >= 5)
    few = dt <= -10 and b is not None and bb and b <= 0.75 * bb
    v = "負けが多い" if many else "負けが少ない" if few else "差が小さい"
    if v != "差が小さい":
        at = s["touch3"] - s["touch3_band"] if s.get("touch3_band") is not None else 0
        ab = (b - s["big12_band"]) if b is not None and s.get("big12_band") is not None else 0
        sign = 1 if v == "負けが多い" else -1
        if not (sign * at >= 5 or sign * ab >= 2.5):
            v += "（値幅で説明できる）"
    return v


class Same(dict):
    """The same rates for every month."""
    def __init__(self, rates):
        super().__init__()
        self.rates = rates

    def get(self, key, default=None):
        return self.rates


def earnings_base(rows, which):
    """v2 base of E5/E6: rates of E0 (every earnings report) of the same period, overall and by range band."""
    a, b = periods("E5")[which]
    rs = [r for r in rows if r["kind"] == "E0" and a <= r["day"] <= b]
    out = {}
    for k in ("all", "小さい", "やや小さい", "やや大きい", "大きい", "不明"):
        g = rs if k == "all" else [r for r in rs if range_class(r.get("range20")) == k]
        t = [r["touch3"] for r in g if r.get("touch3") is not None]
        e = [r["ex12"] for r in g if r.get("ex12") is not None]
        out[k] = (100 * sum(t) / len(t) if t else None, 100 * sum(v <= -30 for v in e) / len(e) if e else None)
    return out


def run(which, path, view_rows, version):
    rows = [r for r in gz(path) if r.get("turn20") and r["turn20"] >= MIN_YEN]
    base = base_rates(view_rows)
    if version == "v2":
        eb = earnings_base(rows, which)
        ebase = Same(eb)
    out = dict(period=which, version=version, events={})
    for k in sorted(NAMES) if version == "v1" else ("E1", "E2", "E3", "E4", "E5", "E6"):
        a, b = periods(k)[which]
        rs = [r for r in rows if r["kind"] == k and a <= r["day"] <= b]
        s = summarize(rs, ebase if version == "v2" and k in ("E5", "E6") else base)
        s["verdict"] = verdict(s)
        s["span"] = [a, b]
        out["events"][f"{k} {NAMES[k]}"] = s
        print(k, NAMES[k], s)
    Path(__file__).with_name(f"events-{which}-{version}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build(sys.argv[2], *sys.argv[3:])
    else:
        run(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
