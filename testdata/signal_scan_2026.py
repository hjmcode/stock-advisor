"""扫描26个形态原语及两两组合找2026仍有效信号（向量化加速版）。"""
import sys
import numpy as np
from itertools import combinations

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives, market_beta)

H = 20
YEARS = ['2022', '2023', '2024', '2025', '2026']


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    p = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mkt_cum = np.cumprod(1 + market_beta(close))
    D, N = close.shape

    # 预计算每个(日,股)持有H日alpha矩阵
    fut = np.full_like(close, np.nan)
    fut[:D - H] = close[H:] / close[:D - H] - 1
    mkt_fut = np.full(D, np.nan)
    mkt_fut[:D - H] = mkt_cum[H:] / mkt_cum[:D - H] - 1
    alpha = fut - mkt_fut[:, None]
    yr = np.array([int(d[:4]) for d in dates])

    keys = list(p.keys())
    cands = [(k, p[k]) for k in keys]
    for a, b in combinations(keys, 2):
        cands.append((f'{a}&{b}', p[a] & p[b]))

    rows = []
    for name, mask in cands:
        m = mask & ~np.isnan(alpha)
        if m.sum() < 50:
            continue
        a26 = alpha[m & (yr[:, None] == 2026)]
        if a26.size < 20:
            continue
        hist = [alpha[m & (yr[:, None] == y)].mean() for y in [2022, 2023, 2024, 2025]
                if (m & (yr[:, None] == y)).sum() >= 20]
        if len(hist) < 4 or any(np.isnan(hist)):
            continue
        rows.append((a26.mean(), a26.size, np.mean(hist),
                     sum(1 for v in hist if v > 0), name))

    print(f'\n===== 2026 alpha>0 且 历史≥3/4年为正（按2026 alpha排序）=====')
    good = sorted([r for r in rows if r[0] > 0 and r[3] >= 3], reverse=True)
    print(f"{'2026alpha':>10}{'26样本':>7}{'历史均':>10}{'正年':>5}  信号")
    print('-' * 88)
    for a26, n26, ah, ph, name in good[:25]:
        print(f'{a26*100:>+9.2f}%{n26:>7}{ah*100:>+9.2f}%{ph:>3}/4  {name}')


if __name__ == '__main__':
    main()
