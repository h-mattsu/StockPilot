"""Signs before a stock starts to rise (the user, 2026-12-24): exploratory, on 2018-01..2021-12 only.

A "start" is a month end after which the stock beat the TOPIX ETF by 15 points or more over the next 3 months
(fwd_3m - mkt_3m >= 0.15; known only afterwards, used only to count). For each sign seen at the month end, two
numbers: how often a start followed it (against the base rate of all stock-months), and how often starts had it
(against how often all stock-months had it). 2022 onwards is left unseen for a fixed test of what looks useful.
Run with the analysis venv (STOCKPILOT_ROOT: where data/ is).
"""
import gzip
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

CODE = Path(__file__).resolve().parents[3]
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", CODE))
sys.path.insert(0, str(CODE))
FIRST, LAST = "2018-01-01", "2021-12-31"
START = 0.15


def num(r, k):
    v = r.get(k)
    try:
        return float(v) if v not in (None, "") else np.nan
    except ValueError:
        return np.nan


def disclosures():
    """Per code: quarters {(fy_end, period): (day, ytd op, forecast op)}, full years {fy_end: op},
    forecasts [(day, fc_end, op, dividend)] in disclosure order."""
    quarters, years, fcs = {}, {}, {}
    for f in sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz")):
        day = date.fromisoformat(f.name[:10])
        if day > date(2022, 3, 31):
            break
        rows = json.load(gzip.open(f))
        rows.sort(key=lambda r: (r.get("DiscTime") or "", r.get("DiscNo") or ""))
        for r in rows:
            c, kind = r.get("Code"), r.get("DocType") or ""
            if not c or "REIT" in kind:
                continue
            per = r.get("CurPerType")
            if "FinancialStatements" in kind:
                if per in ("1Q", "2Q", "3Q"):
                    quarters.setdefault(c, {})[(r.get("CurFYEn"), per)] = (day, num(r, "OP"), num(r, "FOP"))
                    fcs.setdefault(c, []).append((day, r.get("CurFYEn"), num(r, "FOP"), num(r, "FDivAnn")))
                elif per == "FY":
                    years.setdefault(c, {})[r.get("CurFYEn")] = num(r, "OP")
                    fcs.setdefault(c, []).append((day, r.get("NxtFYEn"), num(r, "NxFOP"), num(r, "NxFDivAnn")))
            elif "EarnForecastRevision" in kind:
                fcs.setdefault(c, []).append((day, r.get("CurFYEn"), num(r, "FOP"), np.nan))
            elif "DividendForecastRevision" in kind:
                fcs.setdefault(c, []).append((day, r.get("CurFYEn"), np.nan, num(r, "FDivAnn")))
    return quarters, years, fcs


def year_before(fy_end):
    return f"{int(fy_end[:4]) - 1}{fy_end[4:]}" if fy_end else None


def disclosure_signs(code, t, quarters, years, fcs):
    """progress_gap: the share of the year's forecast operating profit reached by the newest quarter (within 100
    days), minus the share reached by the same quarter a year before (of that year's actual); raised_op / raised_div:
    the forecast operating profit up 3% or more / the forecast dividend up, for the same year, within 3 months."""
    out = dict(progress_gap=np.nan, raised_op=False, raised_div=False)
    q = [(d, k, v) for k, v in quarters.get(code, {}).items() for d in [v[0]] if d <= t and (t - d).days <= 100]
    if q:
        d, (fy, per), (_, ytd, fc) = max(q, key=lambda x: x[0])
        prev = quarters.get(code, {}).get((year_before(fy), per))
        full = years.get(code, {}).get(year_before(fy))
        if prev and fc and fc > 0 and full and full > 0 and not np.isnan(ytd) and not np.isnan(prev[1]):
            out["progress_gap"] = ytd / fc - prev[1] / full
    hist = [x for x in fcs.get(code, []) if x[0] <= t]
    if hist:
        end = hist[-1][1]
        same = [x for x in hist if x[1] == end]
        old = [x for x in same if (t - x[0]).days > 90]
        new_op = next((x[2] for x in reversed(same) if not np.isnan(x[2])), np.nan)
        new_div = next((x[3] for x in reversed(same) if not np.isnan(x[3])), np.nan)
        base = old if old else same[:1]
        old_op = next((x[2] for x in reversed(base) if not np.isnan(x[2])), np.nan)
        old_div = next((x[3] for x in reversed(base) if not np.isnan(x[3])), np.nan)
        if len(same) > 1 or old:
            out["raised_op"] = bool(old_op > 0 and new_op >= old_op * 1.03)
            out["raised_div"] = bool(new_div > old_div)
    return out


P = pd.read_parquet(ROOT / "data" / "longterm" / "panel.parquet")
P = P.sort_values(["code", "day"])
P["turn_ratio"] = P.turnover_20d / P.groupby("code").turnover_20d.transform(lambda s: s.shift(1).rolling(12, 6).mean())
P = P[(P.day >= FIRST) & (P.day <= LAST) & (P.turnover_20d >= 1e8) & (P.days_traded_1y >= 240)].copy()
P = P[P.fwd_3m.notna()]

from stockpilot import swing_data  # noqa: E402

_, bars, _, _ = swing_data.load(ROOT / "data" / "swing", date(2017, 6, 1), date(2022, 1, 31))
etf = pd.Series({pd.Timestamp(d): b["13060"][3] for d, b in bars() if "13060" in b}).sort_index()
P["mkt_past_3m"] = P.day.map(lambda d: etf[:d].iloc[-1] / etf[:d - timedelta(days=91)].iloc[-1] - 1)
P["sector_rank"] = P.groupby(["day", "sector33"]).ret_3m.transform("mean")
P["sector_rank"] = P.groupby("day").sector_rank.rank(pct=True)

quarters, years, fcs = disclosures()
extra = pd.DataFrame([disclosure_signs(c, d.date(), quarters, years, fcs) for c, d in zip(P.code, P.day)],
                     index=P.index)
P = P.join(extra)
P["start"] = (P.fwd_3m - P.mkt_3m) >= START
P["x6"], P["x12"] = P.fwd_6m - P.mkt_6m, P.fwd_12m - P.mkt_12m

SIGNS = {
    "決算の進み方が例年より速い（+10ポイント以上）": P.progress_gap >= 0.10,
    "営業利益の予想を3%以上上方修正（3か月以内）": P.raised_op,
    "配当予想を増額（3か月以内）": P.raised_div,
    "進み方が速い かつ 上方修正": (P.progress_gap >= 0.10) & P.raised_op,
    "出来高（売買代金）がふだんの2倍以上": P.turn_ratio >= 2,
    "52週の高値を更新（高値から1%以内）": P.to_52w_high >= -0.01,
    "1306 が下げた3か月に上げていた": (P.mkt_past_3m < 0) & (P.ret_3m > 0),
    "業種の3か月の上げが上位20%": P.sector_rank >= 0.8,
    "26週の移動平均の上で、直近1か月に上げた（抜けた直後の近似）": (P.px_ma26w > 0) & (P.ret_1m > 0) & (P.px_ma26w < P.ret_1m),
    "割安（予想PER 12倍以下）": (P.v_forward_per > 0) & (P.v_forward_per <= 12),
    "進み方が速い かつ 割安": (P.progress_gap >= 0.10) & (P.v_forward_per > 0) & (P.v_forward_per <= 12),
}
base = P.start.mean()
rows = [dict(兆候="（すべての銘柄・月）", 件数=len(P), 兆候がある割合=100.0, その後に増え始めた=100 * base,
             増え始めの中で兆候があった=100.0, 六か月の1306との差=100 * P.x6.mean(), 十二か月の1306との差=100 * P.x12.mean(),
             十二か月で1306に勝った=100 * (P.x12 > 0).mean())]
for name, m in SIGNS.items():
    m = m.fillna(False).astype(bool)
    s = P[m]
    rows.append(dict(兆候=name, 件数=len(s), 兆候がある割合=100 * m.mean(), その後に増え始めた=100 * s.start.mean(),
                     増え始めの中で兆候があった=100 * m[P.start].mean(), 六か月の1306との差=100 * s.x6.mean(),
                     十二か月の1306との差=100 * s.x12.mean(), 十二か月で1306に勝った=100 * (s.x12 > 0).mean()))
R = pd.DataFrame(rows)
pd.set_option("display.width", 250)
print(R.round(1).to_string(index=False))
R.round(2).to_csv(Path(__file__).with_name("signals-explore.csv"), index=False)
print("progress_gap がある割合 %.0f%%" % (100 * P.progress_gap.notna().mean()))
