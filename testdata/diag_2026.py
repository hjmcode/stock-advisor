"""诊断2026失效原因：分年信号alpha衰减、市场宽度、2026逐笔特征。"""
import sys
from collections import defaultdict
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            market_beta, SLIP, COMM, COMM_MIN, STAMP)
from two_stage import rank_factor

YEARS = ['2021', '2022', '2023', '2024', '2025', '2026']
MAXH = 25


def alpha_by_year(mask, close, dates):
    D, N = close.shape
    mkt = market_beta(close)
    mkt_cum = np.cumprod(1 + mkt)
    ev = np.argwhere(mask & ~np.isnan(close))
    ev = np.array([(g, s) for g, s in ev if g + MAXH < D])
    ac = np.full((len(ev), MAXH + 1), np.nan)
    for k, (g, s) in enumerate(ev):
        p = close[g, s]
        if np.isnan(p) or p <= 0:
            continue
        for h in range(1, MAXH + 1):
            ac[k, h] = close[g + h, s] / p - 1 - (mkt_cum[g + h] / mkt_cum[g] - 1)
    print(f'信号样本 {len(ev)} 个（需有完整{MAXH}日未来数据）')
    print(f"{'年份':<6}{'信号数':>7}" + ''.join(f'{h:>8}' for h in [1, 3, 5, 10, 15, 20, 25]) + '   (信号后第N日累计alpha%)')
    print('-' * 92)
    for y in YEARS:
        sel = [k for k, (g, s) in enumerate(ev) if dates[g][:4] == y]
        if not sel:
            continue
        cells = ''.join(f'{np.nanmean(ac[sel, h])*100:>+8.2f}' for h in [1, 3, 5, 10, 15, 20, 25])
        print(f'{y:<6}{len(sel):>7}{cells}')


def market_width(dates, close):
    """各年：等权基准收益 + 站上MA20的股票占比(市场宽度)均值。"""
    D, N = close.shape
    ma20 = np.full_like(close, np.nan)
    for si in range(N):
        c = close[:, si]
        valid = ~np.isnan(c)
        if valid.sum() < 60:
            continue
        idx = np.where(valid)[0]
        cv = c[idx]
        m = np.full(len(cv), np.nan)
        for i in range(19, len(cv)):
            m[i] = cv[i-19:i+1].mean()
        ma20[idx, si] = m
    breadth = np.nanmean(close > ma20, axis=1)
    mkt = market_beta(close)
    print(f'\n各年市场环境：')
    print(f"{'年份':<6}{'等权基准':>10}{'站上MA20占比':>14}{'信号数占比':>12}")
    print('-' * 44)
    for y in YEARS:
        ym = np.array([d[:4] == y for d in dates])
        if ym.sum() < 2:
            continue
        ret = (np.cumprod(1 + mkt)[ym][-1] / np.cumprod(1 + mkt)[ym][0] - 1) * 100
        print(f'{y:<6}{ret:>+9.1f}%{np.nanmean(breadth[ym])*100:>13.1f}%')


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']

    print('\n===== 分年事件研究：信号后累计alpha =====')
    alpha_by_year(mask, close, dates)
    market_width(dates, close)


if __name__ == '__main__':
    main()
