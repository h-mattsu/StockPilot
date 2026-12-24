"""Numbers behind the theme candidates (thematic-v1, design.md): for each code in CODES, what the market and the
company's own reports said by the close of DAY. The choice of themes and names, and every judgment, is the agent's and
is written in candidates-<DAY>.md; this file only gathers figures so they can be checked and recomputed.

Sources (all under data/, fetched from J-Quants by the daily run): the month-end panel (data/longterm/panel.parquet,
build_panel.py), daily bars (data/swing), margin balances (data/supply/margin) and the summaries of earnings reports
(data/supply/fins_summary). Run with the analysis venv; STOCKPILOT_ROOT: where data/ is. Writes facts-<DAY>.json here.
"""
import gzip
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
from stockpilot import swing_data  # noqa: E402

DAY = date(2026, 12, 24)
CODES = {  # code: theme key (design.md)
    "19410": "labor", "19460": "labor", "17620": "labor", "18030": "labor",
    "90750": "price", "23310": "price",
    "60800": "succession", "61960": "succession",
    "96210": "infra",
    "58030": "ai_contrarian",
    "83060": "rates",
}
GPT_CODES = {  # GPT's own picks of stage 1 (gpt-2026-12-24/gpt-stage1-2026-12-24.csv), kept apart from CODES
    "83310": "gpt_bank", "83680": "gpt_bank",
    "91430": "gpt_logistics", "90690": "gpt_logistics",
    "63510": "gpt_water", "63280": "gpt_water",
    "44930": "gpt_cyber", "44410": "gpt_cyber",
}


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def pct(x, nd=1):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(100 * float(x), nd)


def reports(codes, first):
    """Every earnings summary of the codes disclosed from ``first`` to DAY, oldest first."""
    out = {c: [] for c in codes}
    for f in sorted((ROOT / "data" / "supply" / "fins_summary").glob("*.json.gz")):
        if not (str(first) <= f.name[:10] <= str(DAY)):
            continue
        for r in json.loads(gzip.open(f).read()):
            if r["Code"] in out:
                out[r["Code"]].append(r)
    return out


def quarters(rows):
    """Operating profit per quarter (ordinary profit for banks, which report no operating profit) from the
    year-to-date totals of the earnings summaries, and how the full-year forecast moved."""
    key = "OP" if any(num(r.get("OP")) for r in rows) else "OdP"
    fkey = "FOP" if key == "OP" else "FOdP"
    seen, q, fc = {}, [], []
    for r in rows:
        v = num(r.get(key))
        if v is not None and r.get("CurPerType") in ("1Q", "2Q", "3Q", "FY"):
            seen[(r["CurFYEn"], r["CurPerType"])] = (v, r["DiscDate"])
        f = num(r.get(fkey)) if r.get("CurPerType") != "FY" else num(r.get("NxF" + fkey[1:]) or r.get("NxFOP"))
        if f is not None:
            fc.append(dict(date=r["DiscDate"], period=r.get("CurPerType"), fy_end=r["CurFYEn"] if r.get("CurPerType") != "FY" else r.get("NxtFYEn"),
                           forecast_oku=round(f / 1e8, 1)))
    order = {"1Q": 1, "2Q": 2, "3Q": 3, "FY": 4}
    for (fy, p), (v, d) in sorted(seen.items(), key=lambda kv: (kv[0][0], order[kv[0][1]])):
        prev = seen.get((fy, {"2Q": "1Q", "3Q": "2Q", "FY": "3Q"}.get(p, "")), (0, None))[0] if p != "1Q" else 0
        q.append(dict(fy_end=fy, quarter=p, disclosed=d, profit_oku=round((v - prev) / 1e8, 1)))
    for i, r in enumerate(q):  # the same quarter a year before
        last = [x for x in q[:i] if x["quarter"] == r["quarter"] and x["fy_end"][:4] == str(int(r["fy_end"][:4]) - 1)]
        r["yoy_pct"] = pct(r["profit_oku"] / last[-1]["profit_oku"] - 1) if last and last[-1]["profit_oku"] > 0 else None
    return dict(measure="営業利益" if key == "OP" else "経常利益", quarters=q[-8:], forecasts=fc[-6:])


def main(CODES=CODES, suffix=""):
    """``python facts.py`` writes facts-<DAY>.json for CODES; ``python facts.py gpt`` facts-<DAY>-gpt.json."""
    P = pd.read_parquet(ROOT / "data" / "longterm" / "panel.parquet")
    month_end = P.day.max()
    M = P[P.day == month_end].set_index("code")
    sessions, bars, _, _ = swing_data.load(ROOT / "data" / "swing", first=DAY - timedelta(days=200), last=DAY)
    close, vol = {}, {}
    for d, rows in bars():
        for c in CODES:
            b = rows.get(c)
            if b and b[3]:
                close.setdefault(c, {})[d] = (b[3], b[6])
                vol.setdefault(c, {})[d] = b[4]
    margin = {}
    for f in sorted((ROOT / "data" / "supply" / "margin").glob("*.json.gz"))[-12:]:
        for r in json.loads(gzip.open(f).read()):
            if r["Code"] in CODES:
                margin[r["Code"]] = r
    reps = reports(CODES, date(DAY.year - 3, 1, 1))
    out = []
    for c, theme in CODES.items():
        m = M.loc[c]
        s = pd.Series({d: v[0] for d, v in close[c].items()}).sort_index()
        raw = close[c][max(close[c])][1]
        m5, m65 = s.rolling(5).mean(), s.rolling(65).mean()
        v20 = float(np.mean(list(vol[c].values())[-20:]))
        g = margin.get(c, {})
        long_ = num(g.get("LongVol")) or 0.0
        short = num(g.get("ShrtVol")) or 0.0
        out.append(dict(
            code=c[:4], name=m["name"], theme=theme, close=raw, lot_yen=round(raw * 100),
            cap_oku=round(float(m.v_market_cap) / 100), per=round(float(m.v_forward_per), 1), pbr=round(float(m.v_pbr), 2),
            roe_pct=pct(m.roe_fy), op_margin_pct=pct(m.op_margin), sales_growth_last_fy_pct=pct(m.sales_g),
            op_growth_last_fy_pct=pct(m.op_g), op_forecast_growth_pct=pct(m.fc_op_g), op_ytd_growth_pct=pct(m.ytd_op_g),
            forecast_revision_3m_pct=pct(m.fc_op_rev_3m), div_yield_pct=pct(m.div_yield), ret_3m_pct=pct(m.ret_3m),
            ret_12m_pct=pct(m.ret_12m), from_52w_high_pct=pct(m.to_52w_high), vs_26w_avg_pct=pct(m.px_ma26w),
            day_5_up=bool(m5.iloc[-1] > m5.iloc[-6]), week_13_up=bool(m65.iloc[-1] > m65.iloc[-21]),
            margin_date=g.get("Date"), margin_long_days=round(long_ / v20, 1) if v20 else None,
            margin_ratio=round(long_ / short, 1) if short else None, last_report=m.last_disc and str(m.last_disc)[:10],
            **quarters(reps[c])))
    (HERE / f"facts-{DAY}{suffix}.json").write_text(json.dumps(dict(day=str(DAY), panel_month_end=str(month_end.date()), rows=out),
                                                      ensure_ascii=False, indent=1))
    for r in out:
        print(json.dumps({k: v for k, v in r.items() if k not in ("forecasts",)}, ensure_ascii=False))


if __name__ == "__main__":
    main(GPT_CODES, "-gpt") if sys.argv[1:] == ["gpt"] else main()
