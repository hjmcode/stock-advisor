"""量价第二套模型真实净值验证：超跌+动能拐头 × 成交量条件。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, build_primitives, SLIP, COMM, COMM_MIN, STAMP
from two_stage import rank_factor

INIT = 100000
TOPK = 5
YEARS = ['2022', '2023', '2024', '2025', '2026']


def run(mask, rank, dates, close, high, etf, syms, label, hold=20, partial=True):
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
    print(f'  {label:<44} 全期{eq[-1]/INIT-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'{ntr:>4}笔 | ' + ' '.join(f'{y[2:]}{v:+.0f}%' for y, v in zip(YEARS, yr)))


def main():
    print('加载数据...')
    dates, close, high, low, vol, etf, syms = load_matrix_with_vol()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    base = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape
    z = lambda x: (x - np.nanmean(x)) / (np.nanstd(x) + 1e-9)

    def vma(n):
        out = np.full_like(vol, np.nan)
        for i in range(n, D):
            out[i] = np.nanmean(vol[i-n:i], axis=0)
        return out
    v5, v20 = vma(5), vma(20)
    vr5, vr20 = vol/v5, vol/v20
    bias20 = close/ma20 - 1
    pdif = np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
    pdea = np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]

    rank_oversold = -bias20
    rank_mom = z(-bias20) + z(dif-dea)

    m_shrink5 = (bias20 < -0.05) & (dea > pdea) & (vr5 < 0.8)
    m_shrink20 = (bias20 < -0.05) & (dif > dea) & (vr20 < 0.7)
    m_disable = (bias20 < -0.05) & (dif > pdif) & (vr20 < 0.5)

    print('\n===== 量价模型真实净值（Top5+涨15%卖半+20日）=====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    print('\n[参照] 第一套基线:')
    run((np.abs(close/ma20-1)<0.01)&(ma10>ma20)&(pdif<=pdea)&(dif>dea),
        base, dates, close, high, etf, syms, '[第一套]回踩MA20&MACD金叉')

    print('\n[量价] 超跌&DEA上行+缩量vr5<0.8:')
    for rn, rk in [('超跌幅度',rank_oversold),('超跌+动能',rank_mom),('R5综合',base)]:
        run(m_shrink5, rk, dates, close, high, etf, syms, f'缩量vr5 × {rn}', 20, True)

    print('\n[量价] 超跌&DIF>DEA+缩量vr20<0.7:')
    run(m_shrink20, rank_oversold, dates, close, high, etf, syms, '缩量vr20 × 超跌幅度', 20, True)

    print('\n[量价] 超跌&DIF上行+地量vr20<0.5:')
    run(m_disable, rank_oversold, dates, close, high, etf, syms, '地量vr20 × 超跌幅度', 20, True)


if __name__ == '__main__':
    main()
