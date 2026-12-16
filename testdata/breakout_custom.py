"""为突破型信号定制排序因子/持有期/出场：创20日新高&多头排列。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            SLIP, COMM, COMM_MIN, STAMP)

INIT = 100000
TOPK = 5
YEARS = ['2022', '2023', '2024', '2025', '2026']


def run(mask, rank, dates, close, high, etf, syms, label, hold, partial):
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == '2022')
    cash = float(INIT)
    pos, eq, ntr = [], [], 0

    def sell(sh, px, si):
        nonlocal cash
        gross = sh * px * (1 - SLIP)
        fee = max(gross * COMM, COMM_MIN)
        cash += gross - fee - (0.0 if etf[si] else gross * STAMP)

    for gi in range(start, D):
        rem = []
        for pp in pos:
            si = pp['si']
            if np.isnan(close[gi, si]):
                if gi >= pp['bi'] + hold:
                    sell(pp['shares'], pp['last'], si); ntr += 1
                else:
                    rem.append(pp)
                continue
            px = close[gi, si]
            if partial and not pp['pd'] and not np.isnan(high[gi, si]) and high[gi, si] >= pp['entry'] * 1.15:
                sh, cp = pp['shares'] * .5, pp['cost'] * .5
                sell(sh, pp['entry'] * 1.15, si)
                pp['shares'] -= sh; pp['cost'] -= cp; pp['pd'] = True
            if gi >= pp['bi'] + hold:
                sell(pp['shares'], px, si); ntr += 1
            else:
                rem.append(pp)
        pos = rem
        slots = TOPK - len(pos)
        if slots > 0 and gi < D - 1 and cash >= 10000:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi, idx])[:slots]]:
                    if cash < 10000:
                        break
                    si_ = int(si_)
                    entry = close[gi, si_] * (1 + SLIP)
                    cost = 10000 + max(10000 * COMM, COMM_MIN)
                    cash -= cost
                    pos.append(dict(bi=gi, si=si_, shares=10000/entry, cost=cost,
                                    entry=entry, last=entry, pd=False))
        eq.append(cash + sum(pp['shares'] * close[gi, pp['si']] for pp in pos
                             if not np.isnan(close[gi, pp['si']])))
    eq = np.array(eq)
    ds = dates[start:]
    rets = np.diff(eq) / eq[:-1]
    sharpe = rets.mean() / (rets.std() + 1e-9) * np.sqrt(252)
    mdd = (eq / np.maximum.accumulate(eq) - 1).min()
    yr = []
    for y in YEARS:
        m = np.array([d[:4] == y for d in ds])
        yr.append((eq[m][-1] / eq[m][0] - 1) * 100 if m.sum() > 1 else 0)
    print(f'  {label:<40} 全期{eq[-1]/INIT-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'{ntr:>4}笔 | ' + ' '.join(f'{y[2:]}{v:+.0f}%' for y, v in zip(YEARS, yr)))


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    p = build_primitives(close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape

    ph20 = np.full_like(close, np.nan)
    for i in range(20, D):
        ph20[i] = np.nanmax(high[i-20:i], axis=0)
    ret20 = np.full_like(close, np.nan)
    ret20[20:] = close[20:] / close[:-20] - 1
    brk = close / ph20 - 1  # 突破幅度
    strength = (ma5 - ma20) / ma20  # 多头强度

    mask = (close > ph20) & p['多头排列5>10>20'] & ~np.isnan(ph20)

    def z(x):
        return (x - np.nanmean(x)) / (np.nanstd(x) + 1e-9)

    ranks = {
        '突破幅度': brk,
        '20日动量': ret20,
        '多头强度': strength,
        '突破+动量': z(brk) + z(ret20),
        '突破+动量+强度': z(brk) + z(ret20) + z(strength),
    }

    print('\n===== 突破型信号定制：排序因子 × 持有期 × 是否分批 =====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    print('\n[参照] 基线（回踩模型，用其原排序持20日分批）:')
    from two_stage import rank_factor
    base_rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    run(p['MACD金叉'] & p['回踩MA20'], base_rank, dates, close, high, etf, syms,
        '[基线]回踩MA20&MACD金叉', hold=20, partial=True)

    print('\n[定制1] 各排序因子（持20日+分批）:')
    for rn, rk in ranks.items():
        run(mask, rk, dates, close, high, etf, syms, f'突破&多头 × {rn} × 20日分批', hold=20, partial=True)

    print('\n[定制2] 最佳排序 × 不同持有期（分批）:')
    for h in [10, 30, 40, 60]:
        run(mask, ranks['突破+动量+强度'], dates, close, high, etf, syms,
            f'突破&多头 × 突破+动量+强度 × {h}日分批', hold=h, partial=True)

    print('\n[定制3] 最佳排序 × 不同持有期（不分批,让趋势跑）:')
    for h in [20, 30, 60]:
        run(mask, ranks['突破+动量+强度'], dates, close, high, etf, syms,
            f'突破&多头 × 突破+动量+强度 × {h}日不分批', hold=h, partial=False)


if __name__ == '__main__':
    main()
