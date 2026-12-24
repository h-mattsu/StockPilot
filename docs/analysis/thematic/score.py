"""Forward scoring of the theme records (thematic-v1, design.md section 6): every record-<DAY>*.json here, Claude's
(initial, r2) and GPT's (gpt-s1..s3), scored the same way 3, 6 and 12 months after the day of the record.

For each name and horizon:
- the return from the record's close (the 12/24 close) to the close of the last session on or before the horizon,
  with the stock's dividends of record dates in between (cash, not reinvested, before tax);
- the stop (when the row has one): sold at the stop on the first day the intraday low reaches it, or at the open
  when the stock opens below it. The same with the close below the stop (sold at that close) is shown as a reference;
- 1306 over the same window with its distributions (docs/benchmark/13060-distributions.json), the main comparison;
- the equal-weight average of the stocks of the same 33 sectors with 100 million yen or more traded on the record's
  day, prices only, as the diagnostic (was it the sector or the company?).

Dividends: a stock's record dates are taken as its quarter ends (most TSE companies), the ex-date from the session
calendar. The amount is the actual one when a report has given it by the scoring day, else the latest forecast
("estimated"). Horizons not yet reached are left out of the averages.

Run with the analysis venv: ``python score.py [YYYY-MM-DD]`` (scoring day, default: the newest session in
data/swing); STOCKPILOT_ROOT: where data/ is. Writes score-<scoring day>.json here and prints the averages.
"""
import gzip
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
from stockpilot import etf, swing_data  # noqa: E402
from stockpilot.valuation import add_months, estimated_ex_date, ex_date_from_sessions  # noqa: E402

HORIZONS = (3, 6, 12)  # months
SECTOR_MIN_YEN = 1e8
BENCH = "13060"


def horizon_day(sessions, day, months):
    """The last session on or before ``day`` + ``months``; None while the calendar does not reach that far."""
    end = add_months(day, months)
    if not sessions or sessions[-1] < end:
        return None
    return max(d for d in sessions if d <= end)


def with_stop(path, stop):
    """``path``: [(day, open, high, low, close)] after the entry day up to the horizon. (price, day, how) of the
    exit: at the stop the day the low reaches it, at the open when it opens below, else the last close."""
    for d, o, h, l, c in path:
        if stop is not None and o is not None and o <= stop:
            return o, d, "stop_open"
        if stop is not None and l is not None and l <= stop:
            return stop, d, "stop"
    d, *_, c = path[-1]
    return c, d, "horizon"


def with_close_stop(path, stop):
    """The reference: sold at the first close at or below the stop."""
    for d, o, h, l, c in path:
        if stop is not None and c is not None and c <= stop:
            return c, d, "stop_close"
    d, *_, c = path[-1]
    return c, d, "horizon"


def quarter_ends(fy_end):
    return [add_months(fy_end, -k) for k in (9, 6, 3, 0)]


def dividend_events(reports, asof):
    """``{record date: (yen per share, "actual"|"estimated")}`` from the earnings summaries disclosed by ``asof``."""
    seen = sorted((r for r in reports if r["DiscDate"] <= str(asof)), key=lambda r: r["DiscDate"])
    out = {}
    for r in seen:  # forecasts first, actual amounts overwrite them
        if not r.get("CurFYEn"):
            continue
        fy_end = date.fromisoformat(r["CurFYEn"])
        for q, end in zip(("1Q", "2Q", "3Q", "FY"), quarter_ends(fy_end)):
            v = r.get(f"FDiv{q}")
            if v not in (None, "") and out.get(end, (0, ""))[1] != "actual":
                out[end] = (float(v), "estimated")
    for r in seen:
        q = r.get("CurPerType")
        v = r.get(f"Div{q}") if q in ("1Q", "2Q", "3Q", "FY") else None
        if v not in (None, "") and r.get("CurPerEn"):
            out[date.fromisoformat(r["CurPerEn"])] = (float(v), "actual")
    return out


def paid(events, sessions, entry_day, exit_day, scale):
    """Dividends of the ex-dates after the entry day up to the exit day, on the adjusted basis via ``scale(day)``.
    Returns (yen, "actual"|"estimated"|None)."""
    total, kind = 0.0, None
    for record, (yen, how) in events.items():
        ex = ex_date_from_sessions(record, sessions) or estimated_ex_date(record)
        if entry_day < ex <= exit_day and yen:
            total += yen * scale(ex)
            kind = "estimated" if how == "estimated" or kind == "estimated" else "actual"
    return total, kind


def pct(a, b):
    return None if a is None or not b else round(100 * (a / b - 1), 2)


def summary(results):
    """Averages per verdict over the reached rows: n, mean return, mean excess over 1306, win rate (beat 1306),
    and the ratio of the average gain to the average loss (returns with the stop)."""
    out = {}
    for verdict in sorted({r["verdict"] for r in results}):
        rows = [r for r in results if r["verdict"] == verdict and r.get("ret_pct") is not None]
        if not rows:
            continue
        excess = [r["excess_pct"] for r in rows]
        wins = [r["ret_pct"] for r in rows if r["ret_pct"] > 0]
        losses = [-r["ret_pct"] for r in rows if r["ret_pct"] < 0]
        out[verdict] = dict(
            n=len(rows), ret_pct=round(sum(r["ret_pct"] for r in rows) / len(rows), 2),
            excess_pct=round(sum(excess) / len(excess), 2), beat_1306=sum(e > 0 for e in excess),
            gain_loss_ratio=round((sum(wins) / len(wins)) / (sum(losses) / len(losses)), 2) if wins and losses else None,
            vs_sector_pct=round(sum(r["ret_pct"] - r["sector_pct"] for r in rows if r.get("sector_pct") is not None)
                                / max(1, sum(r.get("sector_pct") is not None for r in rows)), 2))
    return out


def records():
    out = {}
    for p in sorted(HERE.glob("record-*.json")):
        body = json.loads(p.read_text(encoding="utf-8"))
        out[p.stem.removeprefix("record-")] = (date.fromisoformat(body["day"]), body["rows"])
    return out


def reports_of(codes, first, asof):
    out = {c: [] for c in codes}
    for f in sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz")):
        if str(first) <= f.name[:10] <= str(asof):
            for r in json.loads(gzip.open(f).read()):
                if r["Code"] in out:
                    out[r["Code"]].append(r)
    return out


def sectors(day):
    path = ROOT / "data" / "supply" / "sector33" / f"{day:%Y-%m}.json.gz"
    return json.loads(gzip.open(path).read()) if path.exists() else {}


def main(asof=None):
    recs = records()
    first = min(d for d, _ in recs.values())
    sessions, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=first)
    asof = asof or sessions[-1]
    sessions = [d for d in sessions if d <= asof]
    codes = {r["code"] + "0" for _, rows in recs.values() for r in rows} | {BENCH}
    days = {d for d, _ in recs.values()}
    ends = {(d, m): horizon_day(sessions, d, m) for d in days for m in HORIZONS}
    wanted = days | {e for e in ends.values() if e}
    path, whole = {c: {} for c in codes}, {}
    for d, rows in bars():
        if d > asof:
            break
        for c in codes:
            b = rows.get(c)
            if b and b[3]:
                path[c][d] = b
        if d in wanted:
            whole[d] = rows
    reports = reports_of(codes, first - timedelta(days=400), asof)
    distributions = etf.ex_dates(etf.load_distributions(), sessions)
    market = masters.get(f"{first:%Y-%m}", {})

    def scale(c):
        """Adjusted price per raw yen of ``c`` on a day (the bars keep both), for dividends paid per raw share."""
        return lambda d: (lambda b: b[3] / b[6] if b and b[6] else 1.0)(path[c].get(d) or path[c][max(k for k in path[c] if k <= d)])

    out = {}
    for name, (day, rows) in recs.items():
        s33 = sectors(day)
        results = []
        for r in rows:
            c = r["code"] + "0"
            b0 = path[c].get(day)
            base = dict(code=r["code"], name=r["name"], verdict=r["verdict"], close=r["close"], stop=r.get("stop"))
            if not b0:
                results.append(dict(base, error=f"{day} の値がない"))
                continue
            k = b0[3] / b0[6] if b0[6] else 1.0  # raw -> adjusted on the record's day
            if abs(b0[6] - r["close"]) > 0.01 * r["close"]:
                base["warning"] = f"記録の終値 {r['close']} とデータの {b0[6]} が違う"
            for m in HORIZONS:
                end = ends[(day, m)]
                row = dict(base, months=m, horizon_day=end and str(end))
                if end is None or end not in path[c]:
                    results.append(dict(row, status="not_yet" if end is None else "no_price"))
                    continue
                walk = [(d, *path[c][d][:4]) for d in sorted(path[c]) if day < d <= end]
                stop = r.get("stop") and r["stop"] * k
                price, out_day, how = with_stop(walk, stop)
                cprice, cday, chow = with_close_stop(walk, stop)
                div, div_kind = paid(dividend_events(reports[c], asof), sessions, day, out_day, scale(c))
                cdiv, _ = paid(dividend_events(reports[c], asof), sessions, day, cday, scale(c))
                b_in, b_out = path[BENCH].get(day), path[BENCH].get(end)
                bench = None
                if b_in and b_out:
                    bench = pct(b_out[3] + float(etf.paid_between(distributions, day, end)), b_in[3])
                peers = [x for x, sec in s33.items() if sec == s33.get(c) and sec != "9999" and x in market
                         and x in whole.get(day, {}) and x in whole.get(end, {})
                         and (whole[day][x][5] or 0) >= SECTOR_MIN_YEN and whole[day][x][3] and whole[end][x][3]]
                sector = round(sum(pct(whole[end][x][3], whole[day][x][3]) for x in peers) / len(peers), 2) if peers else None
                ret = pct(price + div, b0[3])
                results.append(dict(
                    row, status="reached", exit=how, exit_day=str(out_day), ret_pct=ret,
                    ret_close_stop_pct=pct(cprice + cdiv, b0[3]), close_stop_exit=chow,
                    ret_no_stop_pct=pct(path[c][end][3] + paid(dividend_events(reports[c], asof), sessions, day, end, scale(c))[0], b0[3]),
                    dividend_yen=round(div, 2), dividend_basis=div_kind, etf_1306_pct=bench,
                    excess_pct=None if ret is None or bench is None else round(ret - bench, 2),
                    sector=s33.get(c), sector_pct=sector, sector_names=len(peers)))
        out[name] = dict(day=str(day), results=results, summary={
            str(m): summary([x for x in results if x.get("months") == m and x.get("status") == "reached"])
            for m in HORIZONS})
    body = dict(asof=str(asof), horizons=list(HORIZONS), records=out)
    (HERE / f"score-{asof}.json").write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name, rec in out.items():
        for m in HORIZONS:
            s = rec["summary"][str(m)]
            left = sum(x.get("status") != "reached" for x in rec["results"] if x.get("months") == m)
            print(name, f"{m}か月", json.dumps(s, ensure_ascii=False) if s else f"未到達 {left}銘柄")
    return body


if __name__ == "__main__":
    main(date.fromisoformat(sys.argv[1]) if sys.argv[1:] else None)
