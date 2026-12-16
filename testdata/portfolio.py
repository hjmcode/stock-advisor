"""组合投资验证：第一套(回踩金叉) + 第二套(量价超跌) 各半资金，看收益/回撤改善。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, build_primitives, SLIP, COMM, COMM_MIN, STAMP
from two_stage import rank_factor

CAP = 100000
TOPK = 5
YEARS = ['2022', '2023', '2024', '2025', '2026']


def single_engine(mask, rank, dates, close, high, etf, syms, capital, hold=20):
    """返回逐日净值序列。"""
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == '2022')
    cash = float(capital)
    pos, eq = [], []
    for gi in range(start, D):
        rem = []
        for pp in pos:
            si = pp['si']
            if np.isnan(close[gi, si]):
                if gi >= pp['bi'] + hold:
                    cash += sell(pp['shares'], pp['last'], si, etf)
                else:
                    rem.append(pp)
                continue
            px = close[gi, si]
            if not pp['pd'] and not np.isnan(high[gi, si]) and high[gi, si] >= pp['entry']*1.15:
                sh = pp['shares']*.5
                cash += sell(sh, pp['entry']*1.15, si, etf)
                pp['shares'] -= sh; pp['pd'] = True
            if gi >= pp['bi'] + hold:
                cash += sell(pp['shares'], px, si, etf)
            else:
                rem.append(pp)
        pos = rem
        slots = TOPK - len(pos)
        per = 5000 if capital == 50000 else 10000
        if slots > 0 and gi < D-1 and cash >= per:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi, idx])[:slots]]:
                    if cash < per: break
                    si_ = int(si_)
                    entry = close[gi, si_]*(1+SLIP)
                    cost = per + max(per*COMM, COMM_MIN)
                    cash -= cost
                    pos.append(dict(bi=gi, si=si_, shares=per/entry, cost=cost,
                                    entry=entry, last=entry, pd=False))
        eq.append(cash + sum(pp['shares']*close[gi, pp['si']] for pp in pos
                             if not np.isnan(close[gi, pp['si']])))
    return np.array(eq)


def sell(sh, px, si, etf):
    gross = sh*px*(1-SLIP)
    fee = max(gross*COMM, COMM_MIN)
    return gross - fee - (0.0 if etf[si] else gross*STAMP)


def report(eq, label, capital):
    ds = dates_global[next(i for i,d in enumerate(dates_global) if d[:4]=='2022'):]
    rets = np.diff(eq)/eq[:-1]
    sharpe = rets.mean()/(rets.std()+1e-9)*np.sqrt(252)
    mdd = (eq/np.maximum.accumulate(eq)-1).min()
    yr = []
    for y in YEARS:
        m = np.array([d[:4]==y for d in ds])
        yr.append((eq[m][-1]/eq[m][0]-1)*100 if m.sum()>1 else 0)
    print(f'  {label:<34} 收益{eq[-1]/capital-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% | '
          + ' '.join(f'{y[2:]}{v:+.0f}%' for y,v in zip(YEARS,yr)))


def main():
    global dates_global
    print('加载数据...')
    dates, close, high, low, vol, etf, syms = load_matrix_with_vol()
    dates_global = dates
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    P = build_primitives(close, ma5, ma10, ma20, dif, dea)
    base = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape

    def vma(n):
        out = np.full_like(vol, np.nan)
        for i in range(n, D):
            out[i] = np.nanmean(vol[i-n:i], axis=0)
        return out
    v5, v20 = vma(5), vma(20)
    vr5, vr20 = vol/v5, vol/v20
    bias20 = close/ma20-1
    pdif = np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
    pdea = np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]

    m1 = P['MACD金叉'] & P['回踩MA20']              # 第一套
    m2a = (bias20<-0.05) & (dea>pdea) & (vr5<0.8)   # 第二套A 缩量
    m2b = (bias20<-0.05) & (dif>pdif) & (vr20<0.5)  # 第二套B 地量

    e1_full = single_engine(m1, base, dates, close, high, etf, syms, CAP)
    print('\n===== 单独运行（10万）=====')
    report(e1_full, '[第一套]回踩金叉', CAP)
    e2a_full = single_engine(m2a, base, dates, close, high, etf, syms, CAP)
    report(e2a_full, '[第二套A]缩量超跌', CAP)
    e2b_full = single_engine(m2b, -bias20, dates, close, high, etf, syms, CAP)
    report(e2b_full, '[第二套B]地量超跌', CAP)

    print('\n===== 50/50 组合（各5万独立运行，净值相加）=====')
    e1 = single_engine(m1, base, dates, close, high, etf, syms, 50000)
    e2a = single_engine(m2a, base, dates, close, high, etf, syms, 50000)
    e2b = single_engine(m2b, -bias20, dates, close, high, etf, syms, 50000)
    report(e1+e2a, '组合: 第一套 + 缩量超跌', CAP)
    report(e1+e2b, '组合: 第一套 + 地量超跌', CAP)


if __name__ == '__main__':
    main()
