"""Screen of 2026-12-25 (candidates-2026-12-25.md): liquid stocks without the big-loss classes, with management numbers.

    cd docs/analysis/type-rules && STOCKPILOT_ROOT=/workspaces/StockPilot python3 ../thematic/screen.py OUT.json
Classes to leave out: types C/D/E/F, many short reports (>= 3%), no dividend, loss, expensive or unmeasurable
(PER >= 30, PBR >= 5, no positive EPS forecast), wide daily range (> 4.5%), shares +5% within 12 months (no split),
an investigation committee or a tender offer within 12 months, 100 shares over 500,000 yen.
"""
import gzip, json, os, sys
from pathlib import Path
from datetime import date, timedelta
from collections import deque, defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3])); sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "type-rules"))
from stockpilot import swing_data, stock_types
from collect import Fins, num, op_of
import views10, events
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", Path(__file__).resolve().parents[3]))
day = date(2026, 12, 25)
_, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=day - timedelta(days=420))
rawh = defaultdict(lambda: deque(maxlen=251))
hist, turn, rng, raw = defaultdict(lambda: deque(maxlen=251)), defaultdict(lambda: deque(maxlen=80)), defaultdict(lambda: deque(maxlen=20)), {}
for d, rows in bars():
    for c, b in rows.items():
        if b[3]:
            hist[c].append(b[3]); turn[c].append(b[5] or 0); raw[c] = b[6]; rawh[c].append(b[6] or 0)
            if b[1] and b[2]: rng[c].append((b[1] - b[2]) / b[3])
market = masters.get("2026-12", {})
s33 = json.loads(gzip.open(ROOT / f"data/supply/sector33/{day:%Y-%m}.json.gz").read())
liquid = [c for c in hist if c in market and s33.get(c) not in (None, "9999") and len(turn[c]) >= 20 and sum(list(turn[c])[-20:]) / 20 >= 1e8]
fins = Fins(); fins.upto(day)
shorts = defaultdict(dict)
for p in sorted((ROOT / "data/supply/short_positions").glob("*.json.gz")):
    if p.name[:10] < str(day - timedelta(days=100)): continue
    for r in json.loads(gzip.open(p).read()):
        k = (r.get("SSName"), r.get("DICName"), r.get("FundName")); st = (r["DiscDate"], r["CalcDate"])
        if k not in shorts[r["Code"]] or st >= shorts[r["Code"]][k][0]:
            shorts[r["Code"]][k] = (st, num(r.get("ShrtPosToSO")) or 0, r["DiscDate"])
mf = max(p for p in (ROOT / "data/supply/margin").glob("*.json.gz") if p.stat().st_size > 100 and p.name[:10] <= str(day - timedelta(days=7)))
margin = {r["Code"]: num(r.get("LongVol")) for r in json.loads(gzip.open(mf).read())}
year_ago = str(day - timedelta(days=365))
com = {r["code"] + "0" for r in json.loads(gzip.open(ROOT / "data/supply/committees.json.gz").read())["rows"] if r["disclosed"] >= year_ago}
tob = {e["code"] for e in events.e2_e3() if e["kind"] == "E3" and e["day"] >= year_ago}
# share increase within 12 months (E6 rule without split check is done below with prices not loaded; use events.e5_e6 needs Prices -> approximate with share counts)
ty = stock_types.types_for(ROOT / "data" / "supply", ROOT / "data" / "swing", liquid, day)
def roe(c):
    reps = [r for r in fins.reports.get(c, []) if r.get("CurPerType") == "FY" and r["DiscDate"] <= str(day)]
    if not reps: return None
    r = max(reps, key=lambda r: r["DiscDate"]); npv, eq = num(r.get("NP")), num(r.get("Eq"))
    return npv / eq if npv is not None and eq and eq > 0 else None
def share_jump(c):
    reps = sorted((r["DiscDate"], num(r.get("ShOutFY"))) for r in fins.reports.get(c, []) if num(r.get("ShOutFY")))
    recent = [x for x in reps if x[0] >= year_ago]; before = [x for x in reps if x[0] < year_ago]
    if not recent or not before: return False
    h, rh = list(hist[c]), list(rawh[c])
    if h and rh and h[0] and rh[0] and abs((rh[-1] / h[-1]) / (rh[0] / h[0]) - 1) >= 0.02: return False  # split within the year
    return max(v for _, v in recent) / before[-1][1] - 1 >= 0.05
out = []
names = {}
for k, v in market.items():
    names[k] = v.get("CoName") if isinstance(v, dict) else None
for c in liquid:
    h = list(hist[c]); t = list(turn[c]); price = raw[c]
    f = fins.facts(c, day); bps = views10.bps_of(fins, c, day); avg20 = sum(t[-20:]) / 20
    r = dict(sector=s33[c], op_growth_fy=f.get("op_growth_fy"), q_yoy=f.get("q_yoy"), q_loss=f.get("q_loss"), ups=f.get("ups_12m"), downs=f.get("downs_12m"),
             eps_f=f.get("eps_f"), per=price / f["eps_f"] if f.get("eps_f") and f["eps_f"] > 0 else None, pbr=price / bps if bps and bps > 0 else None,
             ret_12m=h[-1] / h[-251] - 1 if len(h) >= 251 else None, from_high=h[-1] / max(h[-250:]) - 1 if len(h) >= 250 else None,
             range20=sum(rng[c]) / len(rng[c]) if rng[c] else None, turn_ratio=avg20 / (sum(t[:60]) / 60) if len(t) == 80 and sum(t[:60]) else None,
             short_pct=100 * sum(v[1] for v in shorts[c].values() if v[2] >= str(day - timedelta(days=90))),
             margin_days=margin[c] / (avg20 / price) if margin.get(c) and price else None, div_a=fins.div_actual.get(c), div_f=fins.div_forecast.get(c))
    v = views10.v1(r); types = sorted(ty.get(c, set()))
    why = []
    if set(types) & set(stock_types.AVOID): why.append("型" + "".join(types))
    if v["8 需給"] == "空売りが多い": why.append("空売り多い")
    if v["9 還元"] == "無配": why.append("無配")
    if v["1 業績の段階"] == "赤字": why.append("赤字")
    if v["3 割安さ"] in ("割高", "測れない"): why.append(v["3 割安さ"])
    if v["6 値動きの荒さ"] == "大きい": why.append("値幅大")
    if share_jump(c): why.append("増資")
    if c in com: why.append("不祥事調査")
    if c in tob: why.append("TOB")
    if price * 100 > 500000: why.append("50万超")
    out.append(dict(code=c[:4], name=market[c].get("CoName") if isinstance(market[c], dict) else "", sector=s33[c], price=price, yen100=round(price * 100),
                    per=r["per"] and round(r["per"], 1), pbr=r["pbr"] and round(r["pbr"], 2), roe=roe(c) and round(100 * roe(c), 1),
                    q_yoy=None if r["q_yoy"] is None else round(100 * r["q_yoy"]), ups=r["ups"], downs=r["downs"], margin_change=f.get("margin_change") and round(100 * f["margin_change"], 1),
                    div_up=bool(r["div_a"] is not None and r["div_f"] is not None and r["div_f"] > r["div_a"]), range20=round(100 * r["range20"], 1) if r["range20"] else None,
                    ret_12m=r["ret_12m"] and round(100 * r["ret_12m"]), short=round(r["short_pct"], 1), types=types, views={k.split()[1]: x for k, x in v.items()}, exclude=why))
try:  # company names from the J-Quants master (JQUANTS_API_KEY in .env)
    from stockpilot.jquants import JQuantsMarketData
    key = [l.split("=", 1)[1].strip().strip('"') for l in (ROOT / ".env").read_text().splitlines() if l.startswith("JQUANTS_API_KEY=")][0]
    issues = JQuantsMarketData(key).issues(day)
    for o in out:
        o["name"] = getattr(issues.get(o["code"] + "0"), "name", None)
except Exception as e:  # names are only labels
    print("names not fetched:", e)
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False)
ok = [o for o in out if not o["exclude"]]
print("liquid", len(out), "pass", len(ok))
from collections import Counter
print(Counter(w for o in out for w in o["exclude"]).most_common())
