"""量价规律搜索：超跌+动能拐头 叠加成交量条件，向量化alpha评估。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import (calc_indicators, build_primitives, market_beta)

H = 20
YEARS = [2022, 2023, 2024, 2025, 2026]


def main():
    print('加载数据...')
    dates, close, high, low, vol, etf, syms = load_matrix_with_vol()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    P = build_primitives(close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape
    mkt_cum = np.cumprod(1 + market_beta(close))

    fut = np.full_like(close, np.nan)
    fut[:D-H] = close[H:] / close[:D-H] - 1
    mkt_fut = np.full(D, np.nan)
    mkt_fut[:D-H] = mkt_cum[H:] / mkt_cum[:D-H] - 1
    alpha = fut - mkt_fut[:, None]
    yr = np.array([int(d[:4]) for d in dates])

    # 成交量指标
    def vma(n):
        out = np.full_like(vol, np.nan)
        for i in range(n, D):
            out[i] = np.nanmean(vol[i-n:i], axis=0)
        return out
    v5, v10, v20, v60 = vma(5), vma(10), vma(20), vma(60)
    vr5 = vol / v5     # 量比(相对5日)
    vr20 = vol / v20   # 量比(相对20日)

    bias20 = close / ma20 - 1
    prev_dif = np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
    prev_dea = np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]

    # 基础信号（第二套：超跌+动能拐头，排除第一套回踩/金叉）
    bases = {
        '超跌&DIF>DEA': (bias20 < -0.05) & (dif > dea),
        '超跌&DIF上行': (bias20 < -0.05) & (dif > prev_dif),
        '超跌&DEA上行': (bias20 < -0.05) & (dea > prev_dea),
        '空头&DIF>DEA': P['空头排列5<10<20'] & (dif > dea),
    }
    # 成交量条件
    volconds = {
        '放量vr5>1.5': vr5 > 1.5,
        '放量vr5>2': vr5 > 2,
        '温和放量vr5>1.2': vr5 > 1.2,
        '缩量vr5<0.8': vr5 < 0.8,
        '缩量vr20<0.7': vr20 < 0.7,
        '地量vr20<0.5': vr20 < 0.5,
        '放量vr20>1.5': vr20 > 1.5,
    }

    def evaluate(mask):
        m = mask & ~np.isnan(alpha)
        if m.sum() < 200:
            return None
        per = []
        for y in YEARS:
            sel = m & (yr[:, None] == y)
            if sel.sum() < 20:
                return None
            a = alpha[sel].mean()
            if np.isnan(a):
                return None
            per.append((a, sel.sum()))
        return per

    rows = []
    for bn, bm in bases.items():
        for vn, vm in volconds.items():
            per = evaluate(bm & vm)
            if per:
                rows.append((per[-1][0], per[-1][1], np.mean([x[0] for x in per[:4]]),
                             sum(1 for x in per[:4] if x[0] > 0), f'{bn}+{vn}'))
    rows.sort(reverse=True)

    print(f'\n===== 量价规律（超跌+动能 × 成交量条件）按2026 alpha排序 =====')
    print(f"{'26alpha':>9}{'26样本':>7}{'历史均':>9}{'正年':>5}  信号")
    print('-' * 86)
    for a26, n26, ah, ph, name in rows[:35]:
        print(f'{a26*100:>+8.2f}%{n26:>7}{ah*100:>+8.2f}%{ph:>3}/4  {name}')

    # 基准：不带量能条件的原第二套信号
    print('\n[基准 无量能条件]')
    for bn, bm in bases.items():
        per = evaluate(bm)
        if per:
            print(f'  {bn}: 26alpha{per[-1][0]*100:+.2f}% 历史均{np.mean([x[0] for x in per[:4]])*100:+.2f}%')


if __name__ == '__main__':
    main()
