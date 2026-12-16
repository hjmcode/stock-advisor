"""验证每日推荐页面的两套模型今日信号（用与Java服务相同的公式）。"""
import sys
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

print(f'最新交易日: {dates[gi]}')

# 模型1: 回踩MA20 + MA10>MA20 + MACD金叉
pdif = np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
pdea = np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]
m1 = P['回踩MA20'] & (ma10 > ma20) & (pdif <= pdea) & (dif > dea)
idx1 = np.where(m1[gi] & ~np.isnan(close[gi]))[0]
print(f'\n模型1(回踩金叉) 今日信号 {len(idx1)} 只:')
for si in idx1:
    print(f'  {syms[si]} 价{close[gi,si]:.2f} MA20乖离{(close[gi,si]/ma20[gi,si]-1)*100:+.1f}% MACD柱{dif[gi,si]-dea[gi,si]:.4f}')

# 模型2: 超跌<-8% + 量比>2 + DIF>DEA
def vma(n):
    out = np.full_like(vol, np.nan)
    for i in range(n, D):
        out[i] = np.nanmean(vol[i-n:i], axis=0)
    return out
vr20 = vol / vma(20)
bias20 = close/ma20 - 1
m2 = (bias20 < -0.08) & (vr20 > 2.0) & (dif > dea)
idx2 = np.where(m2[gi] & ~np.isnan(close[gi]))[0]
print(f'\n模型2(底部放量) 今日信号 {len(idx2)} 只:')
for si in idx2:
    print(f'  {syms[si]} 价{close[gi,si]:.2f} MA20乖离{bias20[gi,si]*100:+.1f}% 量比{vr20[gi,si]:.2f} MACD柱{dif[gi,si]-dea[gi,si]:.4f}')
