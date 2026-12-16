"""系统搜索独立规律：穷举形态组合，向量化评估20日alpha，剔除第一套(回踩/MACD金叉)规律。"""
import sys
import numpy as np
from itertools import combinations

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives, market_beta)

H = 20
YEARS = [2022, 2023, 2024, 2025, 2026]


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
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

    # 新增形态原语（均线距离/位置分档，非回踩）
    extra = {}
    d520 = (ma5 - ma20) / close
    d1020 = (ma10 - ma20) / close
    bias20 = close / ma20 - 1
    extra['价远高于MA20(>5%)'] = bias20 > 0.05
    extra['价深度低于MA20(<-5%)'] = bias20 < -0.05
    extra['MA5高于MA20(>3%)'] = d520 > 0.03
    extra['MA10低于MA20(<-3%)'] = d1020 < -0.03
    extra['MA5/MA10粘合(1%)'] = np.abs(ma5-ma10)/close < 0.01
    extra['MA10/MA20粘合(1%)'] = np.abs(ma10-ma20)/close < 0.01
    extra['DIF上行'] = dif > np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
    extra['DEA上行'] = dea > np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]
    extra['MACD柱>0'] = dif > dea
    extra['DIF由负转正'] = (dif > 0) & (np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]] < 0)
    P.update(extra)

    # 第一套模型的"禁词"——排除所有含回踩/MACD金叉的规律
    banned = ['回踩', 'MACD金叉']
    keys = [k for k in P if not any(b in k for b in banned)]
    print(f'可用原语 {len(keys)} 个（已排除含回踩/MACD金叉的第一套规律）')

    # 两两、三三组合
    cands = [(k, P[k]) for k in keys]
    for a, b in combinations(keys, 2):
        cands.append((f'{a}&{b}', P[a] & P[b]))
    print(f'枚举候选 {len(cands)} 个...')

    rows = []
    for name, mask in cands:
        m = mask & ~np.isnan(alpha)
        if m.sum() < 300:
            continue
        per = []
        ok = True
        for y in YEARS:
            sel = m & (yr[:, None] == y)
            n = sel.sum()
            if n < 20:
                ok = False; break
            a = alpha[sel].mean()
            if np.isnan(a):
                ok = False; break
            per.append((a, n))
        if not ok:
            continue
        n26 = per[-1][1]
        a26 = per[-1][0]
        ahist = np.mean([x[0] for x in per[:4]])
        poshist = sum(1 for x in per[:4] if x[0] > 0)
        rows.append((a26, n26, ahist, poshist, name))

    print(f'\n===== 独立规律候选：2026 alpha 且 历史为正（剔除第一套）=====')
    good = [r for r in rows if r[0] > 0 and r[3] >= 3 and r[2] > 0]
    good.sort(reverse=True)
    print(f"{'26alpha':>9}{'26样本':>7}{'历史均':>9}{'正年':>5}  信号")
    print('-' * 86)
    for a26, n26, ah, ph, name in good[:40]:
        print(f'{a26*100:>+8.2f}%{n26:>7}{ah*100:>+8.2f}%{ph:>3}/4  {name}')

    print(f'\n===== 历史alpha最高的独立规律（不要求2026）=====')
    rows.sort(key=lambda x: x[2], reverse=True)
    for a26, n26, ah, ph, name in rows[:25]:
        print(f'{a26*100:>+8.2f}%{n26:>7}{ah*100:>+8.2f}%{ph:>3}/4  {name}')


if __name__ == '__main__':
    main()
