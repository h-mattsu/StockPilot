"""Candidates for the individual-stock part of the long-term money (the user, 2026-12-24): cheap, paying dividends,
sound, from the newest month end of data/longterm/panel.parquet (build_panel.py). Writes data/longterm/candidates.json,
which ``python -m stockpilot long-record report`` shows under the record.

The rule is the user's wish written as numbers ("安くて配当が多く、財務が固い"), not a tested one: in protocol-v1 no such
yardstick beat the TOPIX ETF in both periods (result-v1.md). Run with the analysis venv (STOCKPILOT_ROOT: where data/ is).
"""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(os.environ.get("STOCKPILOT_ROOT", Path(__file__).resolve().parents[3]))
TOP, PER_SECTOR = 10, 2
RULE = ("売買代金20日平均1億円以上・過去1年に240日以上売買。時価総額1,000億円以上、自己資本比率40%以上、ROE 8%以上、"
        "予想PER 0〜15倍、今期の営業利益の予想が前期の −5%より上、予想配当利回り3%以上、予想の配当性向70%以下。予想PERの低さ・配当利回り・ROE・自己資本比率の"
        "順位の平均で上から10銘柄（同じ業種は2つまで）。")
SECTORS = {"0050": "水産・農林業", "1050": "鉱業", "2050": "建設業", "3050": "食料品", "3100": "繊維製品",
           "3150": "パルプ・紙", "3200": "化学", "3250": "医薬品", "3300": "石油・石炭製品", "3350": "ゴム製品",
           "3400": "ガラス・土石製品", "3450": "鉄鋼", "3500": "非鉄金属", "3550": "金属製品", "3600": "機械",
           "3650": "電気機器", "3700": "輸送用機器", "3750": "精密機器", "3800": "その他製品", "4050": "電気・ガス業",
           "5050": "陸運業", "5100": "海運業", "5150": "空運業", "5200": "倉庫・運輸関連業", "5250": "情報・通信業",
           "6050": "卸売業", "6100": "小売業", "7050": "銀行業", "7100": "証券、商品先物取引業", "7150": "保険業",
           "7200": "その他金融業", "8050": "不動産業", "9050": "サービス業"}

P = pd.read_parquet(ROOT / "data" / "longterm" / "panel.parquet")
day = P.day.max()
U = P[(P.day == day) & (P.turnover_20d >= 1e8) & (P.days_traded_1y >= 240)].copy()
# the forecast dividend over the forecast EPS of the same summary (one share basis), over the J-Quants forward PER:
# a split after the summary does not move it, as the dividend over today's price would
U["yield"] = np.where(U.fc_eps > 0, U.fc_div / U.fc_eps / U.v_forward_per, np.nan)
U["payout"] = np.where(U.fc_eps > 0, U.fc_div / U.fc_eps, np.nan)
# 2026-12-24 (the user's "which to buy"): larger companies only (in signals_hitmiss.py the larger third missed least,
# 2018-2021, exploratory) and a dividend the profit can pay (a payout over 70% is often a one-off or not lasting)
U = U[(U.v_market_cap >= 100_000) & (U.payout <= 0.7) & (U.eq_ratio >= 0.4) & (U.roe_fy >= 0.08) & (U.v_forward_per > 0) & (U.v_forward_per <= 15)
      & (U.fc_op_g > -0.05) & (U["yield"] >= 0.03)]
U["score"] = (U.v_forward_per.rank(pct=True, ascending=False) + U["yield"].rank(pct=True) + U.roe_fy.rank(pct=True)
              + U.eq_ratio.rank(pct=True))
picked, count = [], {}
for _, r in U.sort_values("score", ascending=False).iterrows():
    if count.get(r.sector33, 0) >= PER_SECTOR:
        continue
    count[r.sector33] = count.get(r.sector33, 0) + 1
    picked.append(r)
    if len(picked) == TOP:
        break
rows = [dict(code=r.code, name=r["name"], sector=SECTORS.get(r.sector33, r.sector33), price=float(r.raw_close),
             per=round(float(r.v_forward_per), 1), pbr=round(float(r.v_pbr), 2), yield_pct=round(100 * float(r["yield"]), 1),
             roe_pct=round(100 * float(r.roe_fy), 1), equity_pct=round(100 * float(r.eq_ratio)),
             cap_oku=round(float(r.v_market_cap) / 100), payout_pct=round(100 * float(r.payout)),
             op_forecast_pct=round(100 * float(r.fc_op_g), 1), ret_12m_pct=round(100 * float(r.ret_12m), 1)
             if not np.isnan(r.ret_12m) else None) for r in picked]
out = dict(day=str(day.date()), rule=RULE, passed=int(len(U)), rows=rows)
(ROOT / "data" / "longterm" / "candidates.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
print(json.dumps(out, ensure_ascii=False, indent=1))
