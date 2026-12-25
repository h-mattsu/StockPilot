"""Exploratory: the largest movers of the last 5 and 20 sessions to the newest cached day, with the types (stock_types,
v1) each had on the first day of the window. Liquid stocks only (20-session mean turnover of 1 oku yen or more).

    PYTHONPATH=. python docs/analysis/type-rules/recent_movers.py   # writes recent-movers-<end>.json here
"""
import json, gzip
from datetime import date, timedelta
from statistics import mean
from collections import Counter
from stockpilot import swing_data, stock_types as st
import os
from pathlib import Path
D=os.environ.get('STOCKPILOT_ROOT', str(Path(__file__).resolve().parents[3])) + '/data'
ses=[date.fromisoformat(s) for s in json.load(open(D+'/swing/sessions.json'))]
end=ses[-1]
_,bars,masters,_=swing_data.load(D+'/swing',first=end-timedelta(days=80),last=end)
close,turn={}, {}
days=[]
for d,rows in bars():
    days.append(d)
    for c,b in rows.items():
        if b[3]:
            close.setdefault(c,{})[d]=b[3]; turn.setdefault(c,{})[d]=b[5] or 0
out={}
for n in (5,20):
    start=days[-1-n]
    s33=json.load(gzip.open(f'{D}/supply/sector33/{start:%Y-%m}.json.gz'))
    prev=[d for d in days if d<=start][-20:]
    uni={}
    for c,cl in close.items():
        if s33.get(c) in (None,'9999') or start not in cl or end not in cl: continue
        if mean(turn[c].get(d,0) for d in prev) < 1e8: continue
        uni[c]=cl[end]/cl[start]-1
    tstart=st.types_for(D+'/supply',D+'/swing',list(uni),start)
    ranked=sorted(uni,key=uni.get,reverse=True)
    k=max(1,len(ranked)//10)
    groups={'top10%':ranked[:k],'bottom10%':ranked[-k:],'all':ranked}
    summ={}
    for g,cs in groups.items():
        cnt=Counter(t for c in cs for t in tstart[c]); none=sum(1 for c in cs if not tstart[c])
        summ[g]=dict(n=len(cs),none=none,**{t:cnt.get(t,0) for t in 'ACDE'})
    bytype={t:(len(v),round(100*mean(v),2),round(100*sum(x>0 for x in v)/len(v))) for t in ['A','C','D','E','none']
            for v in [[uni[c] for c in uni if (t in tstart[c]) or (t=='none' and not tstart[c])]] if v}
    out[n]=dict(start=str(start),end=str(end),universe=len(uni),groups=summ,bytype=bytype,
        top=[(c,round(100*uni[c],1),tstart[c],s33[c]) for c in ranked[:15]],
        bottom=[(c,round(100*uni[c],1),tstart[c],s33[c]) for c in ranked[-15:][::-1]])
json.dump(out,open(str(Path(__file__).with_name(f'recent-movers-{end}.json')),'w'),ensure_ascii=False,indent=1)
for n,o in out.items():
    print('==',n,o['start'],'->',o['end'],'universe',o['universe'])
    for g,v in o['groups'].items(): print(' ',g,v)
    print('  by type (n, mean%, up%)',o['bytype'])
    print('  TOP',o['top']); print('  BOTTOM',o['bottom'])
