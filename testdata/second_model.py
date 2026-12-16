"""第二套独立模型：超跌(价<MA20-5%)+动能拐头(DIF>DEA) 真实净值验证。
与第一套(强势回踩金叉)逻辑相反，5年alpha全正。测试排序×持有期×分批。"""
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
    print(f'  {label:<42} 全期{eq[-1]/INIT-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'{ntr:>4}笔 | ' + ' '.join(f'{y[2:]}{v:+.0f}%' for y, v in zip(YEARS, yr)))


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    P = build_primitives(close, ma5, ma10, ma20, dif, dea)
    bias20 = close / ma20 - 1
    prev_dif = np.r_[np.full((1, close.shape[1]), np.nan, np.float32), dif[:-1]]
    prev_dea = np.r_[np.full((1, close.shape[1]), np.nan, np.float32), dea[:-1]]

    base = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    z = lambda x: (x - np.nanmean(x)) / (np.nanstd(x) + 1e-9)
    ranks2 = {
        'R5综合': base,
        '超跌幅度': -bias20,          # 越超跌越优先
        '动能强度': dif - dea,          # DIF-DEA柱越大越好
        '超跌+动能': z(-bias20) + z(dif-dea),
        'DIF回升': dif - prev_dif,
    }

    m1 = (bias20 < -0.05) & (dif > dea)          # 超跌+动能拐头
    m2 = (bias20 < -0.05) & (dea > prev_dea)     # 超跌+DEA上行
    m3 = (bias20 < -0.05) & (dif > prev_dif)     # 超跌+DIF上行

    print('\n===== 第二套独立模型（超跌+动能拐头）真实净值 =====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    print('\n[参照] 第一套基线:')
    run(P['MACD金叉'] & P['回踩MA20'], base, dates, close, high, etf, syms, '[第一套]回踩MA20&MACD金叉', 20, True)

    print('\n[第二套-信号m1] 超跌<-5% & DIF>DEA:')
    for rn, rk in ranks2.items():
        run(m1, rk, dates, close, high, etf, syms, f'm1 × {rn} × 20日分批', 20, True)

    print('\n[第二套-信号m2] 超跌<-5% & DEA上行:')
    run(m2, ranks2['超跌+动能'], dates, close, high, etf, syms, 'm2 × 超跌+动能 × 20日分批', 20, True)

    print('\n[第二套-信号m3] 超跌<-5% & DIF上行:')
    run(m3, ranks2['超跌+动能'], dates, close, high, etf, syms, 'm3 × 超跌+动能 × 20日分批', 20, True)

    print('\n[第二套-持有期/分批] m1 × 超跌+动能:')
    for h, pt in [(10, True), (30, True), (20, False)]:
        run(m1, ranks2['超跌+动能'], dates, close, high, etf, syms,
            f'm1 × 超跌+动能 × {h}日{"分批" if pt else "不分批"}', h, pt)


if __name__ == '__main__':
    main()
