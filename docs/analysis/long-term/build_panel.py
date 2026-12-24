"""The monthly panel for the medium/long-term study (the user, 2026-12-24): one row per stock and month end.

Point in time: every value of a row is known after the close of its month end (a disclosure of that day included,
whatever its time); the returns ("fwd_*") start at the next session's open. Run with the analysis venv (pandas):

    python build_panel.py            # writes data/longterm/panel.parquet and data/longterm/coverage.json

Inputs (all outside git): data/swing (daily bars of every listed issue, 2016-12..), data/supply/fins_summary (every
financial summary, by disclosure day), data/plan-test (J-Quants valuations and issue lists by day; the month ends
missing there are fetched and saved). Issues that stop trading stay in the panel until their last session: a return
whose exit is past the last session ends at the last close ("delisted" = 1), so the failed and the bought-out count.
"""
import gzip
import json
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

CODE = Path(__file__).resolve().parents[3]
REPO = Path(os.environ.get("STOCKPILOT_ROOT", CODE))  # where data/ is (a worktree has none)
sys.path.insert(0, str(CODE))
os.chdir(REPO)

from stockpilot import swing_data  # noqa: E402

OUT = REPO / "data" / "longterm"
FINS = REPO / "data" / "supply" / "fins_summary"
STORE = REPO / "data" / "plan-test"
MARKET = "13060"  # TOPIX ETF, the yardstick
HORIZONS = {"1m": 21, "3m": 63, "6m": 126, "12m": 252}
HALTED = {date(2020, 10, 1)}  # the exchange's system failure: no bars that day


def api_source():
    for line in (REPO / ".env").read_text().splitlines():
        k, _, v = line.partition("=")
        if k.strip() == "JQUANTS_API_KEY":
            os.environ["JQUANTS_API_KEY"] = v.strip().strip('"').strip("'")
    from stockpilot import plan_test as pt
    from stockpilot.jquants import JQuantsMarketData

    return pt.CachedSource(None, JQuantsMarketData(os.environ["JQUANTS_API_KEY"], retry_rate_limits=True), FINS, STORE)


# ---------------------------------------------------------------- prices

def price_matrices():
    sessions, bars, _, _ = swing_data.load(REPO / "data" / "swing")
    sessions = [d for d in sessions if d not in HALTED]
    days, rows = [], []
    for d, b in bars():
        if d in HALTED:
            continue
        days.append(d)
        rows.append(b)
    codes = sorted({c for b in rows for c in b})
    at = {c: k for k, c in enumerate(codes)}
    shape = (len(days), len(codes))
    o, h, l, c, t, raw = (np.full(shape, np.nan, dtype=np.float32) for _ in range(6))
    for i, b in enumerate(rows):
        for code, x in b.items():
            if x[3] is None:
                continue
            j = at[code]
            o[i, j], h[i, j], l[i, j], c[i, j] = (np.nan if v is None else v for v in x[:4])
            t[i, j] = x[5] or 0
            raw[i, j] = x[6] if x[6] is not None else np.nan
    return days, codes, dict(open=o, high=h, low=l, close=c, turnover=t, raw=raw)


def month_ends(days):
    last = {}
    for i, d in enumerate(days):
        last[(d.year, d.month)] = i
    return sorted(last.values())


def price_features(i, P):
    c, h, t = P["close"], P["high"], P["turnover"]
    now = c[i]
    f = {}
    for name, n in (("ret_1m", 21), ("ret_3m", 63), ("ret_6m", 126), ("ret_12m", 252)):
        f[name] = now / c[i - n] - 1 if i >= n else np.full_like(now, np.nan)
    f["ret_12_1"] = c[i - 21] / c[i - 252] - 1 if i >= 252 else np.full_like(now, np.nan)
    if i >= 252:
        window = c[i - 251:i + 1]
        weekly = window[::-5][::-1]  # every 5th session back from the month end: about 51 weekly closes
        logs = np.diff(np.log(weekly), axis=0)
        f["vol_1y"] = np.nanstd(logs, axis=0) * np.sqrt(52)
        f["to_52w_high"] = now / np.nanmax(h[i - 251:i + 1], axis=0) - 1
        run_max = np.fmax.accumulate(window, axis=0)
        f["maxdd_1y"] = np.nanmin(window / run_max - 1, axis=0)
        f["days_traded_1y"] = np.sum(~np.isnan(window), axis=0).astype(np.float32)
        for name, n in (("ma13w", 65), ("ma26w", 130), ("ma52w", 250)):
            f["px_" + name] = now / np.nanmean(c[i - n + 1:i + 1], axis=0) - 1
        f["ma52w_slope_1m"] = np.nanmean(c[i - 249:i + 1], axis=0) / np.nanmean(c[i - 270:i - 20], axis=0) - 1
    else:
        for name in ("vol_1y", "to_52w_high", "maxdd_1y", "days_traded_1y", "px_ma13w", "px_ma26w", "px_ma52w",
                     "ma52w_slope_1m"):
            f[name] = np.full_like(now, np.nan)
    f["turnover_20d"] = np.nanmean(t[max(0, i - 19):i + 1], axis=0)
    f["close"] = now
    f["raw_close"] = P["raw"][i]
    return f


def last_seen(c):
    """For each session and issue, the index of the newest session up to it with a close (-1 before the first)."""
    idx = np.where(~np.isnan(c), np.arange(len(c))[:, None], -1)
    return np.maximum.accumulate(idx, axis=0)


def labels(i, P, seen, m):
    """Returns bought at the open of session i+1 and sold at the open of session i+1+n (the last close when it
    stopped trading before), with the worst close of the holding and the TOPIX ETF's return over the same sessions."""
    o, c = P["open"], P["close"]
    n_days = len(c)
    out = {}
    if i + 1 >= n_days:
        return out
    entry = o[i + 1]
    for name, n in HORIZONS.items():
        k = i + 1 + n
        if k >= n_days:
            continue
        exit_ = o[k].copy()
        gone = np.isnan(exit_)
        last = seen[k - 1]
        rows = np.arange(c.shape[1])
        fallback = np.where(last >= i + 1, c[np.clip(last, 0, None), rows], np.nan)
        exit_[gone] = fallback[gone]
        out["fwd_" + name] = exit_ / entry - 1
        out["delisted_" + name] = (gone & (last < k - 1)).astype(np.float32)
        out["worst_" + name] = np.nanmin(c[i + 1:k], axis=0) / entry - 1
        out["mkt_" + name] = np.full(c.shape[1], o[k, m] / o[i + 1, m] - 1, dtype=np.float32)
    return out


# ---------------------------------------------------------------- disclosures

def num(r, key):
    v = r.get(key)
    if v in (None, ""):
        v = r.get("NC" + key)
    try:
        return float(v) if v not in (None, "") else np.nan
    except ValueError:
        return np.nan


def fins_states(month_end_days):
    """{day: {code: state}} at each month end, from every summary disclosed up to that day (in disclosure order)."""
    files = sorted(FINS.glob("*.json.gz"))
    state, out = {}, {}
    ends = sorted(month_end_days)
    e = 0
    history = {}  # code -> list of (day, fy_end, forecast op) for the 3-month revision
    for f in files:
        day = date.fromisoformat(f.name[:10])
        while e < len(ends) and ends[e] < day:
            out[ends[e]] = {c: dict(s) for c, s in state.items()}
            e += 1
        rows = json.load(gzip.open(f))
        rows.sort(key=lambda r: (r.get("DiscTime") or "", r.get("DiscNo") or ""))
        for r in rows:
            code, kind = r.get("Code"), r.get("DocType") or ""
            if not code or "REIT" in kind:
                continue
            s = state.setdefault(code, {})
            if "FinancialStatements" in kind:
                fy = r.get("CurPerType") == "FY"
                s["last_disc"] = str(day)
                s["last_period"] = r.get("CurPerType")
                if fy:
                    if s.get("fy_end") and s["fy_end"] != r.get("CurFYEn"):
                        s["prev"] = {k: s.get(k) for k in ("sales", "op", "np", "eps", "fy_end")}
                    s.update(fy_end=r.get("CurFYEn"), sales=num(r, "Sales"), op=num(r, "OP"), odp=num(r, "OdP"),
                             np=num(r, "NP"), eps=num(r, "EPS"), ta=num(r, "TA"), eq=num(r, "Eq"),
                             eq_ratio=num(r, "EqAR"), cfo=num(r, "CFO"), bps=num(r, "BPS"), div=num(r, "DivAnn"),
                             payout=num(r, "PayoutRatioAnn"), shares=num(r, "ShOutFY"), treasury=num(r, "TrShFY"))
                    fc_end, pre = r.get("NxtFYEn"), "NxF"
                else:
                    fc_end, pre = r.get("CurFYEn"), "F"
                    # the same quarter a year before, for the year-on-year growth of the year to date
                    key = (r.get("CurPerType"), r.get("CurPerEn"))
                    q = dict(sales=num(r, "Sales"), op=num(r, "OP"))
                    old = dict(s.get("q_hist", {}))  # a new dict: the month-end copies keep theirs
                    prior = next((v for (p, en), v in old.items() if p == key[0] and en and key[1] and
                                  en[:4] == str(int(key[1][:4]) - 1) and en[5:] == key[1][5:]), None)
                    s["ytd_sales_g"] = q["sales"] / prior["sales"] - 1 if prior and prior["sales"] else np.nan
                    s["ytd_op_g"] = (q["op"] / prior["op"] - 1 if prior and prior["op"] and prior["op"] > 0
                                     else np.nan)
                    old[key] = q
                    s["q_hist"] = {k: v for k, v in old.items() if k[1] and k[1] >= str(int(key[1][:4]) - 2)}
            elif "EarnForecastRevision" in kind:
                fc_end, pre = r.get("CurFYEn"), "F"
            elif "DividendForecastRevision" in kind:
                v = num(r, "FDivAnn")
                if not np.isnan(v):
                    s["fc_div"] = v
                continue
            else:
                continue
            fop = num(r, pre + "OP")
            if not np.isnan(fop) or not np.isnan(num(r, pre + "Sales")):
                s.update(fc_end=fc_end, fc_sales=num(r, pre + "Sales"), fc_op=fop, fc_np=num(r, pre + "Np")
                         if pre == "NxF" else num(r, "FNP"), fc_eps=num(r, pre + "EPS"))
                d = num(r, pre + "DivAnn")
                if not np.isnan(d):
                    s["fc_div"] = d
                history[code] = (history.get(code, []) + [(day, fc_end, fop)])[-12:]  # new list, as above
            s["hist"] = history.get(code, [])
    while e < len(ends):
        out[ends[e]] = {c: dict(s) for c, s in state.items()}
        e += 1
    return out


def fins_row(s, day):
    prev = s.get("prev") or {}
    g = lambda a, b: a / b - 1 if b and not np.isnan(b) and b > 0 and not np.isnan(a) else np.nan
    row = dict(fy_end=s.get("fy_end"), sales=s.get("sales"), op=s.get("op"), np_=s.get("np"),
               eq_ratio=s.get("eq_ratio"), op_margin=s["op"] / s["sales"] if s.get("sales") else np.nan,
               roe_fy=s["np"] / s["eq"] if s.get("eq") and s["eq"] > 0 else np.nan,
               cfo_to_assets=s["cfo"] / s["ta"] if s.get("ta") else np.nan, bps=s.get("bps"),
               sales_g=g(s.get("sales", np.nan), prev.get("sales")), op_g=g(s.get("op", np.nan), prev.get("op")),
               eps_g=g(s.get("eps", np.nan), prev.get("eps")), payout=s.get("payout"),
               ytd_sales_g=s.get("ytd_sales_g", np.nan), ytd_op_g=s.get("ytd_op_g", np.nan),
               fc_end=s.get("fc_end"), fc_sales=s.get("fc_sales"), fc_op=s.get("fc_op"), fc_eps=s.get("fc_eps"),
               fc_div=s.get("fc_div"), last_disc=s.get("last_disc"), last_period=s.get("last_period"))
    row["fc_op_g"] = g(s.get("fc_op", np.nan), s.get("op")) if s.get("fc_end") != s.get("fy_end") else np.nan
    row["fc_sales_g"] = g(s.get("fc_sales", np.nan), s.get("sales")) if s.get("fc_end") != s.get("fy_end") else np.nan
    # the change of the forecast operating profit of the same fiscal year over about 3 months
    old = [(d, e, v) for d, e, v in s.get("hist", []) if e == s.get("fc_end") and (day - d).days >= 80]
    row["fc_op_rev_3m"] = (g(s.get("fc_op", np.nan), old[-1][2]) if old else np.nan)
    return row


# ---------------------------------------------------------------- main

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    days, codes, P = price_matrices()
    ends = month_ends(days)
    print("sessions", len(days), days[0], days[-1], "issues", len(codes), "month ends", len(ends), flush=True)
    source = api_source()
    issues, values = {}, {}
    for i in ends:
        d = days[i]
        try:
            issues[d] = source.issues(d)
            values[d] = source.valuations(d)
        except Exception as err:  # noqa: BLE001 - a month end J-Quants cannot give (before the 10 years) is noted
            print("skip", d, type(err).__name__, err, flush=True)
    states = fins_states([days[i] for i in ends])
    seen = last_seen(P["close"])
    m = codes.index(MARKET)
    frames = []
    for i in ends:
        d = days[i]
        if d not in issues:
            continue
        f = price_features(i, P)
        f.update(labels(i, P, seen, m))
        frame = pd.DataFrame({k: v for k, v in f.items()})
        frame.insert(0, "code", codes)
        frame.insert(0, "day", pd.Timestamp(d))
        iss, val, st = issues[d], values[d], states.get(d, {})
        keep = [c for k, c in enumerate(codes) if c in iss and iss[c].common_stock and not np.isnan(P["close"][i, k])]
        frame = frame[frame.code.isin(keep)].copy()
        frame["name"] = frame.code.map(lambda c: iss[c].name)
        frame["sector33"] = frame.code.map(lambda c: iss[c].sector)
        frame["market"] = frame.code.map(lambda c: iss[c].market)
        for field in ("eps", "forward_eps", "per", "forward_per", "pbr", "roe", "forward_roe", "market_cap"):
            frame["v_" + field] = frame.code.map(lambda c: float(getattr(val[c], field)) if c in val and
                                                 getattr(val[c], field) is not None else np.nan)
        fr = pd.DataFrame([dict(code=c, **fins_row(st[c], d)) for c in frame.code if c in st])
        frame = frame.merge(fr, on="code", how="left") if len(fr) else frame
        frame["div_yield"] = frame.fc_div / frame.raw_close
        frames.append(frame)
        print(d, len(frame), flush=True)
    panel = pd.concat(frames, ignore_index=True)
    for col in panel.columns:
        if panel[col].dtype == np.float64:
            panel[col] = panel[col].astype(np.float32)
    panel.to_parquet(OUT / "panel.parquet", index=False)
    cover = dict(rows=len(panel), month_ends=int(panel.day.nunique()), first=str(panel.day.min().date()),
                 last=str(panel.day.max().date()), issues=int(panel.code.nunique()),
                 per_month=panel.groupby("day").size().describe().round(0).to_dict(),
                 missing_pct={c: round(100 * float(panel[c].isna().mean()), 1) for c in panel.columns})
    (OUT / "coverage.json").write_text(json.dumps(cover, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in cover.items() if k != "missing_pct"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
