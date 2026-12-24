"""Explore (2026-12-24, the user's "5日線が上向き・業績プラスで選べる？"): among the month-end candidates of candidates.py
(2017-2021 only; 2022 on is kept unseen), does the daily/weekly moving-average shape or growing profit go with a better
12 months against the TOPIX ETF (1306)? Data already seen, so exploratory, not a test. Analysis venv; STOCKPILOT_ROOT.
Writes ma-shape-explore.csv.
"""
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(os.environ.get("STOCKPILOT_ROOT", Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from stockpilot import swing_data  # noqa: E402

sessions, bars, _, _ = swing_data.load(ROOT / "data" / "swing")
C = pd.DataFrame({pd.Timestamp(d): {c: b[3] for c, b in rows.items() if b and b[3]} for d, rows in bars()}).T.sort_index()
C = C.drop(pd.Timestamp('2020-10-01'), errors='ignore')
m5, m25, m65 = C.rolling(5).mean(), C.rolling(25).mean(), C.rolling(65).mean()
P = pd.read_parquet(ROOT / 'data' / 'longterm' / 'panel.parquet'); P['day'] = pd.to_datetime(P.day)
def feats(day):
    i = C.index.get_loc(day)
    f = pd.DataFrame({'d_up': m5.iloc[i] > m5.iloc[i-5],              # 5日線が上向き
                      'above25': m5.iloc[i] > m25.iloc[i],
                      'cross': (m5.iloc[i] > m25.iloc[i]) & (m5.iloc[i-10:i] <= m25.iloc[i-10:i]).any(),  # 10日以内に5日線が25日線を上抜け
                      'near': (m5.iloc[i] <= m25.iloc[i]) & (m5.iloc[i] > m5.iloc[i-5]) & (m5.iloc[i] / m25.iloc[i] > 0.99),  # 下で上向き、1%以内
                      'w_up': m65.iloc[i] > m65.iloc[i-20]})               # 13週線が上向き
    return f
def cands(U):
    U = U[(U.turnover_20d >= 1e8) & (U.days_traded_1y >= 240)].copy()
    U['yield'] = np.where(U.fc_eps > 0, U.fc_div / U.fc_eps / U.v_forward_per, np.nan)
    U['payout'] = np.where(U.fc_eps > 0, U.fc_div / U.fc_eps, np.nan)
    return U[(U.v_market_cap >= 100_000) & (U.payout <= 0.7) & (U.eq_ratio >= 0.4) & (U.roe_fy >= 0.08) & (U.v_forward_per > 0)
             & (U.v_forward_per <= 15) & (U.fc_op_g > -0.05) & (U['yield'] >= 0.03)]
rows = []
for day in sorted(P.day.unique()):
    U = cands(P[P.day == day])
    if U.empty or day not in C.index: continue
    f = feats(day); U = U.join(f, on='code'); rows.append(U)
A = pd.concat(rows)
A['pat'] = np.select([A.d_up & A.w_up, A.d_up & ~A.w_up, ~A.d_up & A.w_up], ['日↑週↑ 上昇', '日↑週↓ 反発の初期', '日↓週↑ 押し目'], '日↓週↓ 下落')
A['good'] = (A.fc_op_g > 0) & (A.ytd_op_g > 0)
for h in ['6m', '12m']:
    A['rel'+h] = A['fwd_'+h] - A['mkt_'+h]
E = A[(A.day <= '2021-12-31')]
E[['day', 'code', 'pat', 'cross', 'near', 'good', 'rel6m', 'rel12m', 'worst_12m']].to_csv(Path(__file__).with_name('ma-shape-explore.csv'), index=False)
def show(g, name):
    t = E.groupby(g).agg(n=('rel12m', 'size'), rel6=('rel6m', 'median'), rel12=('rel12m', 'median'), mean12=('rel12m', 'mean'),
                         beat12=('rel12m', lambda s: (s > 0).mean()), worst12=('worst_12m', 'median'))
    print('\n##', name); print(t.round(3).to_string())
print('candidates per month 2017-2021:', E.groupby('day').size().describe().round(1).to_dict())
show(lambda x: 'all', 'すべての候補（2017〜2021の月末）')
show('pat', '日足（5日線の向き）×週足（13週線の向き）')
show('cross', '10日以内に5日線が25日線を上抜けた')
show('near', '5日線が25日線の下で上向き・1%以内（追い越しそう）')
show('good', '業績プラス（今期の予想と直近の累計がともに増益）')
E2 = E[E.good]
t = E2.groupby('pat').agg(n=('rel12m','size'), rel12=('rel12m','median'), beat12=('rel12m', lambda s:(s>0).mean())); print('\n## 業績プラスの中で'); print(t.round(3))
# by year for pattern
print('\n## 年ごと（12か月の1306との差、真ん中）'); print(E.assign(y=E.day.dt.year).pivot_table(index='y', columns='pat', values='rel12m', aggfunc='median').round(3))
