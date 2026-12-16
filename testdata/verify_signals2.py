"""验证2026扫描出的候选信号（真实净值：Top5+涨15%卖半+20日，逐年收益）。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            SLIP, COMM, COMM_MIN, STAMP)
from two_stage import rank_factor

INIT = 100000
TOPK = 5
YEARS = ['2022', '2023', '2024', '2025', '2026']


def sell_proceeds(sh, px, is_etf):
    gross = sh * px * (1 - SLIP)
    fee = max(gross * COMM, COMM_MIN)
    return gross - fee - (0.0 if is_etf else gross * STAMP)


def equity(mask, rank, dates, close, high, etf, syms, label):
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == '2022')
    cash = float(INIT)
    pos, eq, ntr = [], [], 0
    for gi in range(start, D):
        rem = []
        for pp in pos:
            si = pp['si']
            if np.isnan(close[gi, si]):
                if gi >= pp['bi'] + 20:
                    cash += sell_proceeds(pp['shares'], pp['last'], etf[si]); ntr += 1
                else:
                    rem.append(pp)
                continue
            px = close[gi, si]
            if not pp['pd'] and not np.isnan(high[gi, si]) and high[gi, si] >= pp['entry'] * 1.15:
                sh, cp = pp['shares'] * .5, pp['cost'] * .5
                cash += sell_proceeds(sh, pp['entry'] * 1.15, etf[si])
                pp['shares'] -= sh; pp['cost'] -= cp; pp['pd'] = True
            if gi >= pp['bi'] + 20:
                cash += sell_proceeds(pp['shares'], px, etf[si]); ntr += 1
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
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)

    print('\n===== 候选信号真实净值（Top5+涨15%卖半+20日）=====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    equity(p['MACD金叉'] & p['回踩MA20'], rank, dates, close, high, etf, syms, '[基线]MACD金叉&回踩MA20')
    equity(p['价<MA5'] & p['MACD金叉'], rank, dates, close, high, etf, syms, '价<MA5&MACD金叉')
    equity(p['MACD金叉'] & p['均线发散'], rank, dates, close, high, etf, syms, 'MACD金叉&均线发散')
    equity(p['价<MA20'] & p['MACD金叉'], rank, dates, close, high, etf, syms, '价<MA20&MACD金叉')
    equity(p['空头排列5<10<20'] & p['MACD金叉'], rank, dates, close, high, etf, syms, '空头排列&MACD金叉')
    equity(p['MA5金叉MA20'] & p['回踩MA20'], rank, dates, close, high, etf, syms, 'MA5金叉MA20&回踩MA20')


if __name__ == '__main__':
    main()
