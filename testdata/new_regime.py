"""第二套独立模型研究：突破/动量/超跌反弹三类全新逻辑，统一出场公平对比。"""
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
    return eq


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    p = build_primitives(close, ma5, ma10, ma20, dif, dea)
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape

    # 滚动N日最高价（过去窗口，不含当日）：突破=收盘价>过去窗口最高
    def prev_high(n):
        out = np.full_like(close, np.nan)
        for i in range(n, D):
            out[i] = np.nanmax(high[i - n:i], axis=0)
        return out

    ph20, ph60 = prev_high(20), prev_high(60)
    ret20 = np.full_like(close, np.nan)
    ret20[20:] = close[20:] / close[:-20] - 1
    bias20 = close / ma20 - 1

    print('\n===== 第二套独立模型候选（Top5+涨15%卖半+20日）=====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    equity(p['MACD金叉'] & p['回踩MA20'], rank, dates, close, high, etf, syms, '[基线]回踩MA20&MACD金叉')

    print('\n[突破型] 创N日新高:')
    equity((close > ph20) & ~np.isnan(ph20), rank, dates, close, high, etf, syms, '创20日新高')
    equity((close > ph60) & ~np.isnan(ph60), rank, dates, close, high, etf, syms, '创60日新高')
    equity((close > ph20) & p['多头排列5>10>20'], rank, dates, close, high, etf, syms, '创20日新高&多头排列')

    print('\n[动量型] 近20日涨幅:')
    equity((ret20 > 0.15) & p['价>MA20'], rank, dates, close, high, etf, syms, '20日涨>15%&价>MA20')
    equity((ret20 > 0.25), rank, dates, close, high, etf, syms, '20日涨>25%')
    equity((ret20 > 0.10) & p['多头排列5>10>20'], rank, dates, close, high, etf, syms, '20日涨>10%&多头排列')

    print('\n[超跌反弹型] 乖离率过低:')
    equity((bias20 < -0.10) & (dif > dea), rank, dates, close, high, etf, syms, '乖离<-10%&DIF>DEA')
    equity((bias20 < -0.08) & p['MACD金叉'], rank, dates, close, high, etf, syms, '乖离<-8%&MACD金叉')


if __name__ == '__main__':
    main()
