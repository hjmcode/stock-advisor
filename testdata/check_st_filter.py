"""验证排除ST后的今日两套模型信号。"""
import sys, json
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, build_primitives

dates, close, high, low, vol, etf, syms = load_matrix_with_vol()
ma5, ma10, ma20, dif, dea = calc_indicators(close)
P = build_primitives(close, ma5, ma10, ma20, dif, dea)
D, N = close.shape
gi = D - 1

name_idx = {x['symbol']: x['name'] for x in json.load(open('data/stock-list.json', encoding='utf-8'))}
def is_st(sym):
    return 'ST' in name_idx.get(sym, '').upper()

pdif = np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
pdea = np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]
m1 = P['回踩MA20'] & (ma10 > ma20) & (pdif <= pdea) & (dif > dea)
idx1 = np.where(m1[gi] & ~np.isnan(close[gi]))[0]
print(f'最新交易日 {dates[gi]}')
print(f'\n模型1 原始{len(idx1)}只, 排除ST后:')
for si in idx1:
    st = is_st(syms[si])
    print(f'  {syms[si]} {name_idx.get(syms[si],""):<10} {"[ST-排除]" if st else "[保留]"}')

def vma(n):
    out = np.full_like(vol, np.nan)
    for i in range(n, D):
        out[i] = np.nanmean(vol[i-n:i], axis=0)
    return out
vr20 = vol/vma(20)
bias20 = close/ma20 - 1
m2 = (bias20<-0.08)&(vr20>2.0)&(dif>dea)
idx2 = np.where(m2[gi] & ~np.isnan(close[gi]))[0]
print(f'\n模型2 原始{len(idx2)}只, 排除ST后:')
for si in idx2:
    st = is_st(syms[si])
    print(f'  {syms[si]} {name_idx.get(syms[si],""):<10} {"[ST-排除]" if st else "[保留]"}')
