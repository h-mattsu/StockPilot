"""Within the signs of signals.py (fast progress or an upward revision), what goes with a start and what does not.
Exploratory, 2018-01..2021-12 only. Run with the analysis venv (STOCKPILOT_ROOT: where data/ is)."""
import io, contextlib, runpy, sys
import numpy as np, pandas as pd
from datetime import timedelta
sys.argv=["x"]
with contextlib.redirect_stdout(io.StringIO()):
    g = runpy.run_path(str(__import__("pathlib").Path(__file__).with_name("signals.py")))
P, etf = g["P"], g["etf"]
P["mkt_past_1m"] = P.day.map(lambda d: etf[:d].iloc[-1] / etf[:d - timedelta(days=30)].iloc[-1] - 1)
P["react"] = P.ret_1m - P.mkt_past_1m
P["rel3"] = P.ret_3m - P.mkt_past_3m
S = P[(P.progress_gap >= 0.10) | P.raised_op].copy()
print("兆候（進み方が速い または 上方修正）", len(S), "増え始め %.1f%%  12か月差 %+.1f%%" % (100*S.start.mean(), 100*S.x12.mean()))
def show(title, groups):
    print("--", title)
    for name, m in groups:
        x = S[m.fillna(False)]
        print(f"   {name:34s} n={len(x):5d} 増え始め {100*x.start.mean():5.1f}%  6か月差 {100*x.x6.mean():+5.1f}%  12か月差 {100*x.x12.mean():+5.1f}%  12か月で勝ち {100*(x.x12>0).mean():4.0f}%")
show("月末までの1か月の株価の反応（1306との差）", [("+5%以上（素直に上げた）", S.react>=0.05), ("0〜+5%", S.react.between(0,0.05)), ("マイナス（無視された）", S.react<0)])
show("それまでの3か月の上げ（1306との差）", [("+15%以上（もう上がっていた）", S.rel3>=0.15), ("0〜15%", S.rel3.between(0,0.15)), ("マイナス", S.rel3<0)])
show("割安さ（予想PER）", [("12倍以下", (S.v_forward_per>0)&(S.v_forward_per<=12)), ("12〜20倍", S.v_forward_per.between(12,20)), ("20倍超か赤字", (S.v_forward_per>20)|(S.v_forward_per<=0))])
show("売上も伸びているか（直近四半期の累計）", [("売上 +10%以上", S.ytd_sales_g>=0.10), ("0〜10%", S.ytd_sales_g.between(0,0.10)), ("売上は減収", S.ytd_sales_g<0)])
q = S.v_market_cap.quantile([1/3,2/3]).values
show("会社の大きさ（時価総額）", [("小さい3分の1", S.v_market_cap<=q[0]), ("中", S.v_market_cap.between(q[0],q[1])), ("大きい3分の1", S.v_market_cap>q[1])])
show("相場（1306の過去3か月）", [("上げていた", S.mkt_past_3m>0), ("下げていた", S.mkt_past_3m<=0)])
show("自己資本比率", [("50%以上", S.eq_ratio>=0.5), ("50%未満", S.eq_ratio<0.5)])
